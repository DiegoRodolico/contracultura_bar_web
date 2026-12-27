import re

from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.shortcuts import render, redirect, resolve_url, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import number_format
from django.db.models import Avg, Count, Max, Sum, F, Q, Case, When, Value, IntegerField, Prefetch
from django.contrib import messages
from django.db import transaction
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_POST
from collections import Counter
from datetime import datetime, time, timedelta
from django.core.paginator import Paginator
from .models import (
    EstadoPedido,
    Clientes, Productos, Mesas, Pedidos, Categorias, DetallePedido, MovimientosInventario, TipoMovimiento,
    Reservas, EstadoReserva, EstadoMesa, Cajas, CajaCerrada, EstadoCaja, TipoMovimientoCaja, Configuracion, Promocion,
    MovimientosCaja, Perfil, ErrorDelBar, PedidoCerrado, ESTADOS_ABIERTOS, ESTADOS_CERRADOS,
)
from .forms import (
    clienteForm, pedidoForm, iniciarPedidoForm, editarDetalleForm, reponerStockForm,
    productoForm, categoriaForm, ajusteStockForm, filtroHistorialForm, reservaForm, observacionesPedidoForm,
    claveForm, usuarioEditarForm, usuarioNuevoForm, FormaDeCobro, aumentoDePreciosForm, cambioDeMesaForm, juntarPedidosForm, aperturaCajaForm, cobroForm, movimientoCajaForm, cierreCajaForm, configuracionForm, promocionForm,
)
from .backups import Backup
from .precios import AumentoDePrecios
from .analytics import (
    obtener_dataframe_ventas, ventas_por_dia, top_productos,
    ventas_por_categoria, ventas_por_hora, ventas_por_tipo, resumen_general,
    ganancia_por_producto, ventas_por_medio_de_pago, resumen_de_cajas,
)


NIVEL_AGOTADO = 0
NIVEL_CRITICO = 1
NIVEL_BAJO = 2
NIVEL_NORMAL = 3

NIVEL_LABELS = {
    NIVEL_AGOTADO: ('Agotado', 'danger'),
    NIVEL_CRITICO: ('Crítico', 'warning'),
    NIVEL_BAJO: ('Bajo', 'info'),
    NIVEL_NORMAL: ('Normal', 'success'),
}


def nivel_stock(stock, stock_minimo):
    if stock is None or stock <= 0:
        return NIVEL_AGOTADO
    if stock_minimo and stock <= stock_minimo / 2:
        return NIVEL_CRITICO
    if stock <= (stock_minimo or 0):
        return NIVEL_BAJO
    return NIVEL_NORMAL


def productos_con_stock_bajo(solo_activos=True):
    qs = Productos.objects.all()
    if solo_activos:
        qs = qs.filter(activo=True)
    qs = qs.annotate(
        diferencia=F('stock_minimo') - F('stock'),
    ).filter(
        stock__lte=F('stock_minimo')
    ).order_by('-diferencia', 'nombre')

    for p in qs:
        p.nivel = nivel_stock(p.stock, p.stock_minimo)
        p.nivel_label, p.nivel_color = NIVEL_LABELS[p.nivel]
        try:
            p.margen = (p.precio or 0) - (p.costo or 0)
        except TypeError:
            p.margen = 0
    return qs


def obtener_url_de_vuelta(request, url_por_defecto):
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    es_de_este_sitio = url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()})
    return next_url if es_de_este_sitio else resolve_url(url_por_defecto)


def volver_a_next(request, url_por_defecto):
    return redirect(obtener_url_de_vuelta(request, url_por_defecto))


def en_pesos(monto):
    return f'${number_format(monto, 2, force_grouping=True)}'


def dashboard(request):
    hoy = timezone.localdate()
    inicio_hoy = timezone.make_aware(datetime.combine(hoy, time.min))

    pedidos_abiertos = Pedidos.objects.filter(estado__in=ESTADOS_ABIERTOS)

    total_facturado_hoy = Pedidos.objects.filter(estado='ENTREGADO', fecha_cierre__gte=inicio_hoy).aggregate(
        s=Sum('total')
    )['s'] or 0

    stock_critico_qs = productos_con_stock_bajo()
    stock_critico_count = stock_critico_qs.count()
    stock_critico_top = list(stock_critico_qs[:5])

    agotados_count = sum(1 for p in stock_critico_qs if p.nivel == NIVEL_AGOTADO)
    criticos_count = sum(1 for p in stock_critico_qs if p.nivel == NIVEL_CRITICO)
    bajos_count = sum(1 for p in stock_critico_qs if p.nivel == NIVEL_BAJO)

    Reservas.actualizar_estado_mesas()
    mesas_ocupadas = Mesas.objects.filter(estado='OCUPADA')
    mesas_libres = Mesas.objects.filter(estado='LIBRE').count()

    ultimos_pedidos = Pedidos.objects.select_related('mesa', 'cliente').order_by('-fecha_creacion')[:10]

    context = {
        'pedidos_abiertos_count': pedidos_abiertos.count(),
        'total_facturado_hoy': total_facturado_hoy,
        'stock_critico_count': stock_critico_count,
        'stock_agotados_count': agotados_count,
        'stock_criticos_count': criticos_count,
        'stock_bajos_count': bajos_count,
        'mesas_ocupadas_count': mesas_ocupadas.count(),
        'mesas_libres_count': mesas_libres,
        'stock_critico': stock_critico_top,
        'ultimos_pedidos': ultimos_pedidos,
    }
    return render(request, 'dashboard.html', context)


def stock_critico(request):
    productos = productos_con_stock_bajo()
    return render(request, 'stock_critico.html', {
        'productos': productos,
        'total_productos': productos.count(),
    })


MODO_TODOS = 'todos'
MODO_CRITICOS = 'criticos'


DE_MENOR_A_MAYOR = 'asc'
DE_MAYOR_A_MENOR = 'desc'

FLECHA_SEGUN_SENTIDO = {DE_MENOR_A_MAYOR: '▲', DE_MAYOR_A_MENOR: '▼'}

COLUMNAS_DE_REPONER = [
    ('producto', 'Producto', ''),
    ('categoria', 'Categoría', ''),
    ('stock', 'Stock actual', 'text-end'),
    ('minimo', 'Stock mínimo', 'text-end'),
    ('diferencia', 'Diferencia', 'text-end'),
    ('precio', 'Precio', 'text-end'),
    ('nivel', 'Nivel', ''),
]

VALOR_SEGUN_COLUMNA = {
    'producto': lambda producto: producto.nombre.lower(),
    'categoria': lambda producto: producto.categoria.nombre.lower() if producto.categoria else '',
    'stock': lambda producto: producto.stock or 0,
    'minimo': lambda producto: producto.stock_minimo or 0,
    'diferencia': lambda producto: producto.diferencia,
    'precio': lambda producto: producto.precio,
    'nivel': lambda producto: producto.nivel,
}


def columnas_para_ordenar(orden, sentido):
    sentido_actual = {orden: sentido if sentido == DE_MAYOR_A_MENOR else DE_MENOR_A_MAYOR}
    sentido_al_tocar = {DE_MENOR_A_MAYOR: DE_MAYOR_A_MENOR}
    return [
        {
            'clave': clave,
            'titulo': titulo,
            'alineacion': alineacion,
            'flecha': FLECHA_SEGUN_SENTIDO.get(sentido_actual.get(clave), ''),
            'sentido_al_tocar': sentido_al_tocar.get(sentido_actual.get(clave), DE_MENOR_A_MAYOR),
        }
        for clave, titulo, alineacion in COLUMNAS_DE_REPONER
    ]


def reponer(request):
    modo = request.GET.get('modo', MODO_CRITICOS)
    if modo not in (MODO_CRITICOS, MODO_TODOS):
        modo = MODO_CRITICOS

    q = (request.GET.get('q') or '').strip()
    categoria_id = request.GET.get('categoria') or ''

    if modo == MODO_CRITICOS:
        qs = productos_con_stock_bajo()
    else:
        qs = Productos.objects.filter(activo=True).order_by('nombre')
        for p in qs:
            p.nivel = nivel_stock(p.stock, p.stock_minimo)
            p.nivel_label, p.nivel_color = NIVEL_LABELS[p.nivel]
            try:
                p.margen = (p.precio or 0) - (p.costo or 0)
            except TypeError:
                p.margen = 0
            p.diferencia = (p.stock_minimo or 0) - (p.stock or 0)

    productos = [producto for producto in qs if q.lower() in producto.nombre.lower()]
    lista_categorias = Categorias.objects.order_by('nombre')
    ids_de_categorias = frozenset(str(categoria.id) for categoria in lista_categorias)

    if categoria_id in ids_de_categorias:
        productos = [producto for producto in productos if str(producto.categoria_id) == categoria_id]
    else:
        categoria_id = ''

    orden = request.GET.get('orden')
    sentido = request.GET.get('sentido')
    if orden in VALOR_SEGUN_COLUMNA:
        productos.sort(key=VALOR_SEGUN_COLUMNA['producto'])
        productos.sort(key=VALOR_SEGUN_COLUMNA[orden], reverse=sentido == DE_MAYOR_A_MENOR)

    return render(request, 'reponer.html', {
        'productos': productos,
        'total_productos': len(productos),
        'modo': modo,
        'q': q,
        'categoria_id': categoria_id,
        'categorias': lista_categorias,
        'orden': orden,
        'sentido': sentido,
        'columnas': columnas_para_ordenar(orden, sentido),
    })


def reponer_stock(request, producto_id):
    producto = get_object_or_404(Productos, id=producto_id)
    stock_anterior = producto.stock or 0

    if request.method == 'POST':
        form = reponerStockForm(request.POST)
        if form.is_valid():
            cantidad = form.cleaned_data['cantidad']
            nuevo_minimo = form.cleaned_data.get('nuevo_stock_minimo')

            producto.reponer(cantidad, motivo=form.cleaned_data['motivo'], usuario=request.user)
            if nuevo_minimo is not None:
                producto.stock_minimo = nuevo_minimo
                producto.save(update_fields=['stock_minimo'])

            messages.success(
                request,
                f'Stock de "{producto.nombre}" actualizado: {stock_anterior} → {producto.stock}.'
            )
            return volver_a_next(request, 'stock_critico')
    else:
        form = reponerStockForm(initial={'nuevo_stock_minimo': producto.stock_minimo})

    nivel = nivel_stock(producto.stock, producto.stock_minimo)
    nivel_label, nivel_color = NIVEL_LABELS[nivel]

    return render(request, 'reponer_stock.html', {
        'producto': producto,
        'stock_anterior': stock_anterior,
        'form': form,
        'nivel': nivel,
        'nivel_label': nivel_label,
        'nivel_color': nivel_color,
        'url_de_vuelta': obtener_url_de_vuelta(request, 'stock_critico'),
    })


ACCION_SEGUN_TIPO_DE_AJUSTE = {
    TipoMovimiento.PERDIDA: Productos.registrar_perdida,
    TipoMovimiento.AJUSTE: Productos.ajustar_a_conteo,
}


def ajustar_stock(request, producto_id):
    producto_actual = get_object_or_404(Productos, id=producto_id)
    formulario_ajuste = ajusteStockForm(request.POST or None, initial={'tipo': TipoMovimiento.PERDIDA})

    if request.method == 'POST' and formulario_ajuste.is_valid():
        stock_anterior = producto_actual.stock or 0
        accion = ACCION_SEGUN_TIPO_DE_AJUSTE[formulario_ajuste.cleaned_data['tipo']]
        try:
            datos = formulario_ajuste.cleaned_data
            accion(producto_actual, datos['cantidad'], datos['motivo'], usuario=request.user)
            messages.success(request, f'Stock de "{producto_actual.nombre}": {stock_anterior} → {producto_actual.stock}.')
            return volver_a_next(request, f"{reverse('historial_stock')}?producto={producto_actual.id}")
        except ErrorDelBar as error:
            formulario_ajuste.add_error('cantidad', str(error))

    return render(request, 'formulario.html', {
        'formulario': formulario_ajuste,
        'titulo': f'Pérdida o ajuste: {producto_actual.nombre} (stock actual: {producto_actual.stock or 0})',
        'texto_boton': 'Registrar',
        'url_cancelar': reverse('producto'),
    })


def historial_stock(request):
    formulario_filtros = filtroHistorialForm(request.GET or None)

    filtros_elegidos = formulario_filtros.cleaned_data if formulario_filtros.is_valid() else {}
    dias = filtros_elegidos.get('dias') or 30
    desde = timezone.now() - timedelta(days=dias)

    filtros_de_la_consulta = {
        campo: valor for campo, valor in filtros_elegidos.items() if valor and campo != 'dias'
    }
    movimientos = MovimientosInventario.objects.filter(
        fecha__gte=desde, **filtros_de_la_consulta
    ).select_related('producto', 'pedido', 'usuario')

    resumen_por_tipo = {
        fila['tipo']: fila
        for fila in movimientos.values('tipo').annotate(
            unidades=Sum('cantidad'),
            valor=Sum(F('cantidad') * F('costo_unitario')),
        )
    }
    resumen = [
        {
            'etiqueta': etiqueta,
            'unidades': resumen_por_tipo.get(tipo, {}).get('unidades') or 0,
            'valor': abs(resumen_por_tipo.get(tipo, {}).get('valor') or 0),
        }
        for tipo, etiqueta in TipoMovimiento.choices
    ]

    pagina = Paginator(movimientos, 50).get_page(request.GET.get('page'))

    parametros = request.GET.copy()
    parametros.pop('page', None)

    return render(request, 'historial_stock.html', {
        'formulario_filtros': formulario_filtros,
        'movimientos': pagina,
        'resumen': resumen,
        'dias': dias,
        'parametros': parametros.urlencode(),
    })


def reservas(request):
    Reservas.actualizar_estado_mesas()
    reservas_activas = Reservas.objects.filter(estado=EstadoReserva.ACTIVA).select_related('mesa')

    reservas_cerradas_hoy = (
        Reservas.objects.filter(fecha_hora__date=timezone.localdate())
        .exclude(estado=EstadoReserva.ACTIVA)
        .select_related('mesa')
    )

    return render(request, 'reservas.html', {
        'reservas_activas': reservas_activas,
        'reservas_cerradas_hoy': reservas_cerradas_hoy,
    })


def reserva_nueva(request):
    formulario_reserva = reservaForm(request.POST or None, initial={'mesa': request.GET.get('mesa')})

    if request.method == 'POST' and formulario_reserva.is_valid():
        reserva_nueva = formulario_reserva.save()
        Reservas.actualizar_estado_mesas()
        messages.success(request, f'Reserva de {reserva_nueva.nombre} guardada.')
        return redirect('reservas')

    return render(request, 'formulario.html', {
        'formulario': formulario_reserva,
        'titulo': 'Nueva reserva',
        'texto_boton': 'Guardar reserva',
        'url_cancelar': reverse('reservas'),
    })


def reserva_editar(request, reserva_id):
    reserva_actual = get_object_or_404(Reservas, id=reserva_id, estado=EstadoReserva.ACTIVA)
    formulario_reserva = reservaForm(request.POST or None, instance=reserva_actual)

    if request.method == 'POST' and formulario_reserva.is_valid():
        formulario_reserva.save()
        Reservas.actualizar_estado_mesas()
        messages.success(request, f'Reserva de {reserva_actual.nombre} actualizada.')
        return redirect('reservas')

    return render(request, 'formulario.html', {
        'formulario': formulario_reserva,
        'titulo': f'Editar reserva de {reserva_actual.nombre}',
        'texto_boton': 'Guardar cambios',
        'url_cancelar': reverse('reservas'),
    })


@require_POST
def reserva_llego(request, reserva_id):
    reserva_actual = get_object_or_404(Reservas, id=reserva_id)
    try:
        reserva_actual.cumplir()
        datos_del_pedido = urlencode({
            'mesa': reserva_actual.mesa_id,
            'observaciones': reserva_actual.texto_para_pedido,
        })
        return redirect(f"{reverse('iniciar_pedido')}?{datos_del_pedido}")
    except ErrorDelBar as error:
        messages.warning(request, str(error))
        return redirect('reservas')


@require_POST
def reserva_cancelar(request, reserva_id):
    reserva_actual = get_object_or_404(Reservas, id=reserva_id)
    try:
        reserva_actual.cancelar()
        messages.info(request, f'Reserva de {reserva_actual.nombre} cancelada.')
    except ErrorDelBar as error:
        messages.warning(request, str(error))
    return redirect('reservas')


def cliente(request):
    cliente = Clientes.objects.order_by('-puntos', 'nombre')
    return render(request, 'cliente.html', {'cliente': cliente})


def cliente_detalle(request, cliente_id):
    cliente_actual = get_object_or_404(Clientes, id=cliente_id)
    pedidos_entregados = cliente_actual.pedidos_set.filter(estado='ENTREGADO')

    resumen = pedidos_entregados.aggregate(
        cantidad_pedidos=Count('id'),
        total_gastado=Sum('total'),
        ticket_promedio=Avg('total'),
        ultima_visita=Max('fecha_creacion'),
    )

    productos_favoritos = (
        DetallePedido.objects.filter(pedido__in=pedidos_entregados)
        .values('producto__nombre')
        .annotate(unidades=Sum('cantidad'))
        .order_by('-unidades')[:5]
    )

    return render(request, 'cliente_detalle.html', {
        'cliente': cliente_actual,
        'resumen': resumen,
        'productos_favoritos': productos_favoritos,
        'ultimos_pedidos': cliente_actual.pedidos_set.select_related('mesa').order_by('-fecha_creacion')[:10],
        'puntos_por_pedido': Clientes.PUNTOS_POR_PEDIDO,
    })


def agregar_cliente(request):
    formulario_cliente = clienteForm(request.POST or None, request.FILES or None)
    if formulario_cliente.is_valid():
        cliente_nuevo = formulario_cliente.save()
        messages.success(request, f'Cliente "{cliente_nuevo.nombre}" agregado.')
        return redirect('cliente')
    return render(request, 'agregar_cliente.html', {'formulario_cliente': formulario_cliente})

def editar_cliente(request, cliente_id):
    cliente_actual = get_object_or_404(Clientes, id=cliente_id)
    formulario_cliente = clienteForm(request.POST or None, instance=cliente_actual)
    if formulario_cliente.is_valid():
        formulario_cliente.save()
        messages.success(request, f'Cliente "{cliente_actual.nombre}" actualizado.')
        return redirect('cliente')
    return render(request, 'editar_cliente.html', {
        'formulario_cliente': formulario_cliente,
        'cliente': cliente_actual,
    })

@require_POST
def eliminar_cliente(request, cliente_id):
    cliente_actual = get_object_or_404(Clientes, id=cliente_id)
    nombre = cliente_actual.nombre

    cantidad_pedidos = Pedidos.objects.filter(cliente=cliente_actual).count()
    if cantidad_pedidos > 0:
        messages.error(request, f'No se puede eliminar a "{nombre}": tiene {cantidad_pedidos} pedido(s).')
        return redirect('cliente')

    cliente_actual.delete()
    messages.success(request, f'Cliente "{nombre}" eliminado.')
    return redirect('cliente')


def mesas(request):
    mesas, mesas_libres, mesas_ocupadas, mesas_reservadas = _mesas_para_grid()
    return render(request, 'mesas.html', {
        'mesas': mesas,
        'mesas_libres': mesas_libres,
        'mesas_ocupadas': mesas_ocupadas,
        'mesas_reservadas': mesas_reservadas,
    })


def mostrar_mesas(request):
    mesas, mesas_libres, mesas_ocupadas, mesas_reservadas = _mesas_para_grid()
    return render(request, 'mostrar_mesas.html', {
        'mesas': mesas,
        'mesas_libres': mesas_libres,
        'mesas_ocupadas': mesas_ocupadas,
        'mesas_reservadas': mesas_reservadas,
    })


def pedido(request):
    vista = request.GET.get('vista', 'activos')
    if vista not in ('activos', 'historial'):
        vista = 'activos'

    q = (request.GET.get('q') or '').strip()
    estado = (request.GET.get('estado') or '').strip()

    activos_estados = ESTADOS_ABIERTOS
    cerrados_estados = ESTADOS_CERRADOS

    if vista == 'activos':
        qs = Pedidos.objects.filter(estado__in=activos_estados)
    else:
        qs = Pedidos.objects.filter(estado__in=cerrados_estados)

    if estado in (activos_estados | cerrados_estados):
        qs = qs.filter(estado=estado)

    if q:
        if q.isdecimal():
            qs = qs.filter(Q(id=int(q)) | Q(mesa__numero=int(q)))
        else:
            qs = qs.filter(cliente__nombre__icontains=q)

    qs = qs.select_related('mesa', 'cliente').order_by('-fecha_creacion')

    activos_count = Pedidos.objects.filter(estado__in=activos_estados).count()
    cerrados_count = Pedidos.objects.filter(estado__in=cerrados_estados).count()

    page_obj = None
    paginated = False
    if vista == 'historial':
        paginator = Paginator(qs, 20)
        page_number = request.GET.get('page') or 1
        try:
            page_obj = paginator.page(int(page_number))
        except Exception:
            page_obj = paginator.page(1)
        pedidos = page_obj.object_list
        paginated = True
    else:
        pedidos = list(qs[:100])

    return render(request, 'pedido.html', {
        'pedidos': pedidos,
        'vista': vista,
        'q': q,
        'estado': estado,
        'estados_activos': activos_estados,
        'estados_cerrados': cerrados_estados,
        'activos_count': activos_count,
        'cerrados_count': cerrados_count,
        'page_obj': page_obj,
        'paginated': paginated,
    })


def url_de_la_mesa(mesa, pedido_id):
    url_del_pedido = reverse('ticket_pedido', args=[pedido_id]) if pedido_id else reverse('pedido')
    return {
        EstadoMesa.LIBRE: f"{reverse('iniciar_pedido')}?mesa={mesa.id}",
        EstadoMesa.OCUPADA: url_del_pedido,
        EstadoMesa.RESERVADA: reverse('reservas'),
    }[mesa.estado]


def _mesas_para_grid():
    Reservas.actualizar_estado_mesas()
    mesas_qs = list(Mesas.objects.order_by('numero'))

    proxima_reserva = {}
    reservas_de_las_proximas_horas = Reservas.objects.filter(
        estado=EstadoReserva.ACTIVA, fecha_hora__lte=timezone.now() + timedelta(hours=12),
    )
    for reserva in reservas_de_las_proximas_horas:
        proxima_reserva.setdefault(reserva.mesa_id, reserva)

    pedido_abierto_de_cada_mesa = dict(
        Pedidos.objects.filter(estado__in=ESTADOS_ABIERTOS, mesa__isnull=False).order_by('id').values_list('mesa_id', 'id')
    )

    cantidad_por_estado = Counter(mesa.estado for mesa in mesas_qs)

    mesas = [
        {
            'obj': mesa,
            'id': mesa.id,
            'numero': mesa.numero,
            'estado': mesa.estado,
            'ubicacion': mesa.get_ubicacion_display(),
            'capacidad': mesa.capacidad,
            'reserva': proxima_reserva.get(mesa.id),
            'url': url_de_la_mesa(mesa, pedido_abierto_de_cada_mesa.get(mesa.id)),
        }
        for mesa in mesas_qs
    ]

    return (
        mesas,
        cantidad_por_estado[EstadoMesa.LIBRE],
        cantidad_por_estado[EstadoMesa.OCUPADA],
        cantidad_por_estado[EstadoMesa.RESERVADA],
    )


def iniciar_pedido(request):
    formulario_inicial = iniciarPedidoForm(request.POST or None, initial={
        'mesa': request.GET.get('mesa'),
        'observaciones': request.GET.get('observaciones'),
    })
    if request.method == 'POST' and formulario_inicial.is_valid():
        with transaction.atomic():
            formulario_inicial.instance.abierto_por = request.user
            pedido_nuevo = formulario_inicial.save()
            if pedido_nuevo.mesa:
                pedido_nuevo.mesa.ocupar()

        return redirect('ticket_pedido', pedido_id=pedido_nuevo.id)

    mesas, mesas_libres, mesas_ocupadas, mesas_reservadas = _mesas_para_grid()

    return render(request, 'iniciar_pedido.html', {
        'formulario_inicial': formulario_inicial,
        'mesas': mesas,
        'mesas_libres': mesas_libres,
        'mesas_ocupadas': mesas_ocupadas,
        'mesas_reservadas': mesas_reservadas,
    })


COLOR_SEGUN_NIVEL = {
    NIVEL_AGOTADO: 'danger',
    NIVEL_CRITICO: 'danger',
    NIVEL_BAJO: 'warning-emphasis',
    NIVEL_NORMAL: 'muted',
}


def productos_para_cargar():
    promociones_vigentes = Promocion.vigentes_ahora()
    return [
        {
            'producto': producto,
            'agotado': (producto.stock or 0) <= 0,
            'color_del_stock': COLOR_SEGUN_NIVEL[nivel_stock(producto.stock, producto.stock_minimo)],
            'promocion': next((promocion for promocion in promociones_vigentes if promocion.incluye(producto)), None),
        }
        for producto in Productos.objects.filter(activo=True).select_related('categoria').order_by('categoria__nombre', 'nombre')
    ]


def ticket_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    formulario_pedido = pedidoForm(request.POST or None)
    mensaje_error = None

    if request.method == 'POST' and formulario_pedido.is_valid():
        try:
            pedido_actual.agregar_producto(
                formulario_pedido.cleaned_data['producto'],
                formulario_pedido.cleaned_data['cantidad'],
                formulario_pedido.cleaned_data['nota'],
                usuario=request.user,
            )
            return redirect('ticket_pedido', pedido_id=pedido_actual.id)
        except ErrorDelBar as error:
            mensaje_error = str(error)

    return render(request, 'ticket_pedido.html', {
        'pedido': pedido_actual,
        'detalles': pedido_actual.detallepedido_set.select_related('producto'),
        'formulario_pedido': formulario_pedido,
        'productos_para_cargar': productos_para_cargar() if pedido_actual.abierto else [],
        'categorias': Categorias.objects.filter(productos__activo=True).distinct().order_by('nombre'),
        'formulario_observaciones': observacionesPedidoForm(instance=pedido_actual),
        'formulario_cobro': cobroForm(pedido=pedido_actual, initial={
            'personas': request.GET.get('personas', 2), 'falta_en_pantalla': pedido_actual.falta_pagar,
        }),
        'pagos': pedido_actual.pagos,
        'formas_de_cobro': FormaDeCobro.choices,
        'forma_elegida': request.GET.get('forma', FormaDeCobro.TODO),
        'formulario_mesa': cambioDeMesaForm(),
        'formulario_juntar': juntarPedidosForm(pedido=pedido_actual),
        'hay_caja_abierta': Cajas.hay_una_abierta(),
        'mensaje_error': mensaje_error,
    })


@require_POST
def pedido_observaciones(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    try:
        pedido_actual.actualizar_observaciones(request.POST.get('observaciones', ''))
        messages.success(request, 'Observaciones guardadas.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect('ticket_pedido', pedido_id=pedido_actual.id)


def editar_detalle(request, detalle_id):
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    url_ticket = reverse('ticket_pedido', args=[detalle.pedido.id])

    formulario_editar = editarDetalleForm(request.POST or None, initial={'cantidad': detalle.cantidad, 'nota': detalle.nota})

    if not detalle.pedido.abierto:
        messages.error(request, str(PedidoCerrado(detalle.pedido)))
        return redirect(url_ticket)

    if formulario_editar.is_valid():
        try:
            nota = formulario_editar.cleaned_data['nota'].replace('\r\n', '\n')
            detalle.editar(formulario_editar.cleaned_data['cantidad'], nota, usuario=request.user)
            return redirect(url_ticket)
        except ErrorDelBar as error:
            formulario_editar.add_error('cantidad', str(error))

    return render(request, 'editar_detalle.html', {
        'formulario_editar': formulario_editar,
        'detalle': detalle,
    })


@require_POST
def eliminar_detalle(request, detalle_id):
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    pedido_id = detalle.pedido.id
    try:
        detalle.quitar(usuario=request.user)
    except ErrorDelBar as error:
        messages.error(request, str(error))
    except DetallePedido.DoesNotExist:
        messages.info(request, 'Ese producto ya se había quitado del pedido.')
    return redirect('ticket_pedido', pedido_id=pedido_id)


@require_POST
def cambiar_unidades(request, detalle_id):
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    try:
        if request.POST.get('accion') == 'sumar':
            detalle.pedido.agregar_producto(detalle.producto, 1, usuario=request.user)
        else:
            detalle.restar_una(usuario=request.user)
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect('ticket_pedido', pedido_id=detalle.pedido_id)


@require_POST
def cambiar_de_mesa(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    formulario_mesa = cambioDeMesaForm(request.POST)
    if not formulario_mesa.is_valid():
        messages.error(request, 'Elegí una mesa que esté libre.')
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)
    try:
        pedido_actual.cambiar_de_mesa(formulario_mesa.cleaned_data['mesa'])
        messages.success(request, f'Pedido #{pedido_actual.id} pasado a la mesa {pedido_actual.mesa.numero}.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect('ticket_pedido', pedido_id=pedido_actual.id)


@require_POST
def juntar_pedidos(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    formulario_juntar = juntarPedidosForm(request.POST, pedido=pedido_actual)
    if not formulario_juntar.is_valid():
        messages.error(request, 'Elegí un pedido abierto para juntar.')
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)
    pedido_destino = formulario_juntar.cleaned_data['pedido_destino']
    try:
        pedido_actual.juntar_con(pedido_destino, usuario=request.user)
        messages.success(request, f'El pedido #{pedido_actual.id} se juntó con el #{pedido_destino.id}.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)
    return redirect('ticket_pedido', pedido_id=pedido_destino.id)


@require_POST
def cambiar_estado_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    try:
        pedido_actual.cambiar_estado(request.POST.get('estado'))
        messages.success(request, f'Pedido #{pedido_actual.id}: {pedido_actual.get_estado_display()}.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return volver_a_next(request, reverse('ticket_pedido', args=[pedido_actual.id]))


def cocina(request):
    return render(request, 'cocina.html', {'pedidos': Pedidos.en_cocina()})


def cocina_pedidos(request):
    return render(request, 'cocina_pedidos.html', {'pedidos': Pedidos.en_cocina()})


@require_POST
def cocina_listo(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    cantidades_en_pantalla = {
        int(detalle_id): int(cantidad)
        for detalle_id, cantidad in re.findall(r'(\d+):(\d+)', request.POST.get('cantidades', ''))
    }
    try:
        pedido_actual.marcar_preparado(cantidades_en_pantalla)
        if pedido_actual.estado == EstadoPedido.LISTO:
            messages.success(request, f'Pedido #{pedido_actual.id} listo.')
        else:
            messages.warning(request, f'El pedido #{pedido_actual.id} todavía tiene productos para preparar.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect('cocina')


COBRAR_SEGUN_FORMA = {
    FormaDeCobro.TODO: lambda pedido, formulario, pago: pedido.cobrar(*pago),
    FormaDeCobro.PARTES: lambda pedido, formulario, pago: pedido.cobrar_parte_igual(formulario.cleaned_data['personas'], *pago),
    FormaDeCobro.CONSUMO: lambda pedido, formulario, pago: pedido.cobrar_consumo(formulario.unidades_por_detalle, *pago),
    FormaDeCobro.MONTO: lambda pedido, formulario, pago: pedido.cobrar_monto(formulario.cleaned_data['monto'], *pago),
}


@transaction.atomic
def registrar_cobro(pedido_actual, formulario_cobro, usuario):
    datos = formulario_cobro.cleaned_data
    if datos['falta_en_pantalla'] is not None:
        pedido_actual.verificar_lo_que_falta(datos['falta_en_pantalla'])
    COBRAR_SEGUN_FORMA[datos['forma']](pedido_actual, formulario_cobro, (datos['medio_de_pago'], usuario))


def url_para_seguir_cobrando(pedido_actual, datos):
    parametros = {'forma': datos['forma']}
    if datos['personas']:
        parametros['personas'] = max(datos['personas'] - 1, 1)
    return f"{reverse('ticket_pedido', args=[pedido_actual.id])}?{urlencode(parametros)}#pagos"


@require_POST
def cerrar_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    formulario_cobro = cobroForm(request.POST, pedido=pedido_actual)
    if not formulario_cobro.is_valid():
        messages.error(request, f'No se cobró. {formulario_cobro.primer_error}')
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)
    try:
        registrar_cobro(pedido_actual, formulario_cobro, request.user)
        if pedido_actual.abierto:
            ultimo_pago, falta_pagar = pedido_actual.pagos.last(), pedido_actual.falta_pagar
            messages.success(request, f'Pago de {en_pesos(ultimo_pago.monto)} registrado. Faltan {en_pesos(falta_pagar)}.')
            return redirect(url_para_seguir_cobrando(pedido_actual, formulario_cobro.cleaned_data))
        messages.success(request, f'Pedido #{pedido_actual.id} cobrado ({en_pesos(pedido_actual.total)}) y entregado.')
    except ErrorDelBar as error:
        messages.warning(request, str(error))
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)
    if Configuracion.actual().imprimir_ticket_al_cobrar:
        return redirect(reverse('ticket_impreso', args=[pedido_actual.id]) + '?imprimir=1')
    return redirect('pedido')


@require_POST
def devolver_pagos(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    try:
        pedido_actual.devolver_pagos(request.user)
        messages.info(request, f'Se devolvieron los pagos del pedido #{pedido_actual.id}.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect('ticket_pedido', pedido_id=pedido_actual.id)


@require_POST
def devolver_un_pago(request, pago_id):
    pago = get_object_or_404(MovimientosCaja, id=pago_id, pedido__isnull=False)
    try:
        pago.pedido.devolver_un_pago(pago, request.user)
        messages.info(request, f'Se devolvió el pago de {en_pesos(pago.monto)} ({pago.get_medio_de_pago_display()}).')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect(reverse('ticket_pedido', args=[pago.pedido_id]) + '#pagos')


def ticket_impreso(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    return render(request, 'ticket_impreso.html', {
        'pedido': pedido_actual,
        'detalles': pedido_actual.detallepedido_set.select_related('producto'),
        'pagos': pedido_actual.resumen_de_pagos(),
        'configuracion': Configuracion.actual(),
        'imprimir_automaticamente': request.GET.get('imprimir') == '1',
    })


@require_POST
def enviar_comanda(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    try:
        lineas_nuevas = pedido_actual.enviar_comanda()
    except ErrorDelBar as error:
        messages.warning(request, str(error))
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)
    configuracion = Configuracion.actual()
    return render(request, 'comanda.html', {
        'pedido': pedido_actual,
        'lineas': lineas_nuevas,
        'configuracion': configuracion,
        'imprimir_automaticamente': configuracion.imprimir_comanda_al_enviar,
    })


def comanda_completa(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    return render(request, 'comanda.html', {
        'pedido': pedido_actual,
        'lineas': pedido_actual.comanda_completa(),
        'es_reimpresion': True,
        'configuracion': Configuracion.actual(),
    })


@require_POST
def cancelar_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    try:
        pedido_actual.cancelar(usuario=request.user)
        messages.info(request, f'Pedido #{pedido_actual.id} cancelado y stock repuesto.')
    except ErrorDelBar as error:
        messages.warning(request, str(error))
    return redirect('pedido')


def producto(request):
    ver_inactivos = request.GET.get('inactivos') == '1'
    productos = Productos.objects.filter(activo=not ver_inactivos).order_by('nombre')

    categorias = Categorias.objects.prefetch_related(
        Prefetch('productos_set', queryset=productos)
    ).order_by('nombre')

    # Productos sin categoría asignada (categoria puede ser null)
    productos_sin_categoria = productos.filter(categoria__isnull=True)

    return render(request, 'producto.html', {
        'categorias': categorias,
        'productos_sin_categoria': productos_sin_categoria,
        'ver_inactivos': ver_inactivos,
        'hay_productos': productos.exists(),
        'inactivos_count': Productos.objects.filter(activo=False).count(),
    })


def aumentar_precios(request):
    formulario_aumento = aumentoDePreciosForm(request.POST or request.GET or None)
    aumento = None
    if formulario_aumento.is_valid():
        aumento = AumentoDePrecios(**formulario_aumento.cleaned_data)

    if request.method == 'POST' and aumento:
        try:
            cantidad = aumento.aplicar(request.POST.get('huella_de_precios'))
            messages.success(request, f'Precios actualizados: {cantidad} producto{"" if cantidad == 1 else "s"}.')
            return redirect('producto')
        except ErrorDelBar as error:
            messages.error(request, str(error))

    return render(request, 'aumentar_precios.html', {
        'formulario_aumento': formulario_aumento,
        'aumento': aumento,
        'filas': aumento.vista_previa() if aumento else [],
        'hay_promos_de_precio_fijo': Promocion.objects.filter(activa=True, precio_fijo__isnull=False).exists(),
    })


def producto_nuevo(request):
    categoria_elegida = request.GET.get('categoria')
    formulario_producto = productoForm(request.POST or None, initial={'categoria': categoria_elegida})

    if request.method == 'POST' and formulario_producto.is_valid():
        producto_nuevo = formulario_producto.save()
        messages.success(request, f'Producto "{producto_nuevo.nombre}" creado.')
        return redirect('producto')

    return render(request, 'formulario.html', {
        'formulario': formulario_producto,
        'titulo': 'Nuevo producto',
        'texto_boton': 'Crear producto',
        'url_cancelar': reverse('producto'),
    })


def producto_editar(request, producto_id):
    producto_actual = get_object_or_404(Productos, id=producto_id)
    formulario_producto = productoForm(request.POST or None, instance=producto_actual)

    if request.method == 'POST' and formulario_producto.is_valid():
        formulario_producto.save()
        messages.success(request, f'Producto "{producto_actual.nombre}" actualizado.')
        return redirect('producto')

    return render(request, 'formulario.html', {
        'formulario': formulario_producto,
        'titulo': f'Editar producto: {producto_actual.nombre}',
        'texto_boton': 'Guardar cambios',
        'url_cancelar': reverse('producto'),
    })


MENSAJE_SEGUN_ACTIVO = {
    True: '"{}" volvió a la carta.',
    False: '"{}" se desactivó: ya no aparece en la carta ni en los pedidos.',
}


@require_POST
def producto_activar(request, producto_id):
    producto_actual = get_object_or_404(Productos, id=producto_id)
    producto_actual.alternar_activo()
    messages.info(request, MENSAJE_SEGUN_ACTIVO[producto_actual.activo].format(producto_actual.nombre))
    return volver_a_next(request, 'producto')


def categorias(request):
    lista_categorias = Categorias.objects.all().order_by('nombre')

    lista_categorias = lista_categorias.annotate(
        activos=Count('productos', filter=Q(productos__activo=True)),
        inactivos=Count('productos', filter=Q(productos__activo=False)),
    )

    return render(request, 'categorias.html', {'categorias': lista_categorias})


def categoria_nueva(request):
    formulario_categoria = categoriaForm(request.POST or None)

    if request.method == 'POST' and formulario_categoria.is_valid():
        categoria_nueva = formulario_categoria.save()
        messages.success(request, f'Categoría "{categoria_nueva.nombre}" creada.')
        return redirect('categorias')

    return render(request, 'formulario.html', {
        'formulario': formulario_categoria,
        'titulo': 'Nueva categoría',
        'texto_boton': 'Crear categoría',
        'url_cancelar': reverse('categorias'),
    })


def categoria_editar(request, categoria_id):
    categoria_actual = get_object_or_404(Categorias, id=categoria_id)
    formulario_categoria = categoriaForm(request.POST or None, instance=categoria_actual)

    if request.method == 'POST' and formulario_categoria.is_valid():
        formulario_categoria.save()
        messages.success(request, f'Categoría "{categoria_actual.nombre}" actualizada.')
        return redirect('categorias')

    return render(request, 'formulario.html', {
        'formulario': formulario_categoria,
        'titulo': f'Editar categoría: {categoria_actual.nombre}',
        'texto_boton': 'Guardar cambios',
        'url_cancelar': reverse('categorias'),
    })


@require_POST
def categoria_eliminar(request, categoria_id):
    categoria_actual = get_object_or_404(Categorias, id=categoria_id)
    cantidad_productos = categoria_actual.productos_set.count()

    if cantidad_productos > 0:
        messages.error(request, f'No se puede eliminar "{categoria_actual.nombre}": tiene {cantidad_productos} '
                                f'producto(s). Pasalos a otra categoría primero.')
    else:
        categoria_actual.delete()
        messages.success(request, f'Categoría "{categoria_actual.nombre}" eliminada.')

    return redirect('categorias')


def analytics_view(request):
    try:
        dias = int(request.GET.get('dias', 30))
    except ValueError:
        dias = 30
    dias = min(max(dias, 1), 365)
    df = obtener_dataframe_ventas(dias=dias)

    if df.empty:
        contexto = {'sin_datos': True, 'dias': dias}
        return render(request, 'analytics.html', contexto)

    productos_por_ganancia = ganancia_por_producto(df)
    contexto = {
        'sin_datos': False,
        'dias': dias,
        'resumen': resumen_general(df, dias),
        'mas_ganancia': productos_por_ganancia[:10],
        'menor_margen': sorted(productos_por_ganancia, key=lambda fila: fila['margen'])[:5],
        'ventas_medio_de_pago': ventas_por_medio_de_pago(dias),
        'cajas': resumen_de_cajas(dias),
        'ventas_por_dia': ventas_por_dia(df, dias),
        'top_productos': top_productos(df),
        'ventas_categoria': ventas_por_categoria(df),
        'ventas_hora': ventas_por_hora(df),
        'ventas_tipo': ventas_por_tipo(df),
    }
    return render(request, 'analytics.html', contexto)


ACCION_SEGUN_TIPO_DE_MOVIMIENTO = {
    TipoMovimientoCaja.INGRESO: Cajas.registrar_ingreso,
    TipoMovimientoCaja.EGRESO: Cajas.registrar_egreso,
}


def caja(request):
    try:
        caja_actual = Cajas.caja_abierta()
    except CajaCerrada:
        return render(request, 'caja.html', {
            'formulario_apertura': aperturaCajaForm(),
            'ultima_caja': Cajas.objects.filter(estado=EstadoCaja.CERRADA).first(),
        })

    return render(request, 'caja.html', {
        'caja': caja_actual,
        'movimientos': caja_actual.movimientoscaja_set.select_related('pedido', 'usuario'),
        'resumen_por_medio_de_pago': caja_actual.resumen_por_medio_de_pago(),
        'total_ventas': caja_actual.total_ventas(),
        'efectivo_esperado': caja_actual.calcular_efectivo_esperado(),
        'pedidos_abiertos': Pedidos.objects.filter(estado__in=ESTADOS_ABIERTOS).count(),
        'formulario_movimiento': movimientoCajaForm(initial={'tipo': TipoMovimientoCaja.EGRESO}),
        'formulario_cierre': cierreCajaForm(),
    })


@require_POST
def caja_abrir(request):
    formulario_apertura = aperturaCajaForm(request.POST)
    if not formulario_apertura.is_valid():
        messages.error(request, 'El efectivo inicial tiene que ser un monto válido.')
        return redirect('caja')
    try:
        caja_nueva = Cajas.abrir(formulario_apertura.cleaned_data['monto_inicial'], request.user)
        messages.success(request, f'{caja_nueva} abierta con {en_pesos(caja_nueva.monto_inicial)}.')
    except ErrorDelBar as error:
        messages.warning(request, str(error))
    return redirect('caja')


@require_POST
def caja_movimiento(request):
    formulario_movimiento = movimientoCajaForm(request.POST)
    if not formulario_movimiento.is_valid():
        messages.error(request, 'Revisá el movimiento: falta el tipo, el monto o la descripción.')
        return redirect('caja')
    datos = formulario_movimiento.cleaned_data
    try:
        caja_actual = Cajas.caja_abierta()
        registrar_movimiento = ACCION_SEGUN_TIPO_DE_MOVIMIENTO[datos['tipo']]
        registrar_movimiento(caja_actual, datos['monto'], datos['medio_de_pago'], datos['descripcion'], request.user)
        messages.success(request, f'Movimiento registrado: {datos["descripcion"]} ({en_pesos(datos["monto"])}).')
    except ErrorDelBar as error:
        messages.warning(request, str(error))
    return redirect('caja')


@require_POST
def caja_cerrar(request):
    formulario_cierre = cierreCajaForm(request.POST)
    if not formulario_cierre.is_valid():
        messages.error(request, 'Anotá el efectivo que contaste para cerrar la caja.')
        return redirect('caja')
    try:
        caja_actual = Cajas.caja_abierta()
        caja_actual.cerrar(
            formulario_cierre.cleaned_data['efectivo_contado'],
            formulario_cierre.cleaned_data['observaciones'],
            usuario=request.user,
        )
        messages.success(request, f'{caja_actual} cerrada.')
        Backup.crear_y_avisar_si_falla(request)
    except ErrorDelBar as error:
        messages.warning(request, str(error))
        return redirect('caja')
    return redirect('caja_detalle', caja_id=caja_actual.id)


def cajas_historial(request):
    cajas_cerradas = Cajas.objects.filter(estado=EstadoCaja.CERRADA).select_related('usuario').annotate(
        total_ventas=Sum('movimientoscaja__monto', filter=Q(movimientoscaja__tipo=TipoMovimientoCaja.VENTA)),
        cantidad_ventas=Count('movimientoscaja__pedido', filter=Q(movimientoscaja__tipo=TipoMovimientoCaja.VENTA), distinct=True),
    ).order_by('-fecha_apertura')
    return render(request, 'cajas_historial.html', {
        'cajas': Paginator(cajas_cerradas, 30).get_page(request.GET.get('page')),
    })


def caja_detalle(request, caja_id):
    caja_elegida = get_object_or_404(Cajas, id=caja_id)
    if not request.permisos['cajas_historial'] and caja_elegida != Cajas.objects.first():
        raise PermissionDenied
    return render(request, 'caja_detalle.html', {
        'caja': caja_elegida,
        'movimientos': caja_elegida.movimientoscaja_set.select_related('pedido', 'usuario'),
        'resumen_por_medio_de_pago': caja_elegida.resumen_por_medio_de_pago(),
        'total_ventas': caja_elegida.total_ventas(),
    })


def usuarios(request):
    return render(request, 'usuarios.html', {
        'direccion_para_celulares': settings.DIRECCION_PARA_CELULARES,
        'usuarios': [
            {'cuenta': usuario, 'rol': Perfil.rol_de(usuario)}
            for usuario in User.objects.order_by('-is_active', 'username')
        ],
    })


def usuario_nuevo(request):
    formulario_usuario = usuarioNuevoForm(request.POST or None)

    if request.method == 'POST' and formulario_usuario.is_valid():
        usuario_creado = formulario_usuario.save()
        messages.success(request, f'Usuario "{usuario_creado}" creado.')
        return redirect('usuarios')

    return render(request, 'formulario.html', {
        'formulario': formulario_usuario,
        'titulo': 'Nuevo usuario',
        'texto_boton': 'Crear usuario',
        'url_cancelar': reverse('usuarios'),
    })


def usuario_editar(request, usuario_id):
    usuario_elegido = get_object_or_404(User.objects.filter(is_superuser=False).exclude(id=request.user.id), id=usuario_id)
    formulario_usuario = usuarioEditarForm(request.POST or None, instance=usuario_elegido)

    if request.method == 'POST' and formulario_usuario.is_valid():
        formulario_usuario.save()
        messages.success(request, f'Usuario "{usuario_elegido}" guardado.')
        return redirect('usuarios')

    return render(request, 'formulario.html', {
        'formulario': formulario_usuario,
        'titulo': 'Editar usuario',
        'texto_boton': 'Guardar cambios',
        'url_cancelar': reverse('usuarios'),
    })


def usuario_clave(request, usuario_id):
    usuario_elegido = get_object_or_404(User.objects.filter(Q(is_superuser=False) | Q(id=request.user.id)), id=usuario_id)
    formulario_clave = claveForm(usuario_elegido, request.POST or None)

    if request.method == 'POST' and formulario_clave.is_valid():
        formulario_clave.save()
        if usuario_elegido == request.user:
            update_session_auth_hash(request, usuario_elegido)
        messages.success(request, f'Contraseña de "{usuario_elegido}" cambiada.')
        return redirect('usuarios')

    return render(request, 'formulario.html', {
        'formulario': formulario_clave,
        'titulo': f'Cambiar la contraseña de {usuario_elegido}',
        'texto_boton': 'Cambiar contraseña',
        'url_cancelar': reverse('usuarios'),
    })


def configuracion(request):
    formulario_configuracion = configuracionForm(request.POST or None, instance=Configuracion.actual())

    if request.method == 'POST' and formulario_configuracion.is_valid():
        formulario_configuracion.save()
        messages.success(request, 'Configuración guardada.')
        return redirect('configuracion')

    return render(request, 'formulario.html', {
        'formulario': formulario_configuracion,
        'titulo': 'Configuración del ticket y la impresora',
        'texto_boton': 'Guardar',
        'url_cancelar': reverse('dashboard'),
    })


def backups(request):
    return render(request, 'backups.html', {
        'backups': Backup.carpeta().listar(),
        'carpeta': settings.CARPETA_DE_BACKUPS,
        'carpeta_extra': settings.CARPETA_EXTRA_DE_BACKUPS,
        'cantidad_maxima': settings.CANTIDAD_DE_BACKUPS,
    })


@require_POST
def backup_crear(request):
    try:
        archivo = Backup.crear()
        messages.success(request, f'Backup guardado: {archivo.name}.')
    except ErrorDelBar as error:
        messages.error(request, str(error))
    return redirect('backups')


def promociones(request):
    return render(request, 'promociones.html', {
        'promociones': Promocion.objects.prefetch_related('categorias', 'productos'),
    })


def promocion_nueva(request):
    formulario_promocion = promocionForm(request.POST or None)

    if request.method == 'POST' and formulario_promocion.is_valid():
        promocion_creada = formulario_promocion.save()
        messages.success(request, f'Promoción "{promocion_creada}" creada.')
        return redirect('promociones')

    return render(request, 'formulario.html', {
        'formulario': formulario_promocion,
        'titulo': 'Nueva promoción',
        'texto_boton': 'Crear promoción',
        'url_cancelar': reverse('promociones'),
    })


def promocion_editar(request, promocion_id):
    promocion_actual = get_object_or_404(Promocion, id=promocion_id)
    formulario_promocion = promocionForm(request.POST or None, instance=promocion_actual)

    if request.method == 'POST' and formulario_promocion.is_valid():
        formulario_promocion.save()
        messages.success(request, f'Promoción "{promocion_actual}" guardada.')
        return redirect('promociones')

    return render(request, 'formulario.html', {
        'formulario': formulario_promocion,
        'titulo': f'Editar promoción: {promocion_actual}',
        'texto_boton': 'Guardar cambios',
        'url_cancelar': reverse('promociones'),
    })


MENSAJE_SEGUN_PROMOCION_ACTIVA = {
    True: 'Promoción "{}" activada.',
    False: 'Promoción "{}" desactivada.',
}


@require_POST
def promocion_activar(request, promocion_id):
    promocion_actual = get_object_or_404(Promocion, id=promocion_id)
    promocion_actual.alternar_activa()
    messages.success(request, MENSAJE_SEGUN_PROMOCION_ACTIVA[promocion_actual.activa].format(promocion_actual))
    return redirect('promociones')


@require_POST
def promocion_eliminar(request, promocion_id):
    promocion_actual = get_object_or_404(Promocion, id=promocion_id)
    try:
        promocion_actual.eliminar()
        messages.success(request, f'Promoción "{promocion_actual}" eliminada.')
    except ErrorDelBar as error:
        messages.warning(request, str(error))
    return redirect('promociones')
