from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.http import HttpResponse
from django.utils import timezone
from django.db.models import Sum, F, Q, Case, When, Value, IntegerField, Prefetch
from django.db.models.functions import Coalesce
from django.contrib import messages
from django.db import transaction
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from datetime import timedelta
from .models import Clientes, Productos, Mesas, Pedidos, Categorias, DetallePedido, EstadoPedido
from .forms import clienteForm, pedidoForm, iniciarPedidoForm, editarDetalleForm, reponerStockForm
import json
from .analytics import (
    obtener_dataframe_ventas, ventas_por_dia, top_productos,
    ventas_por_categoria, ventas_por_hora, ventas_por_tipo, resumen_general,
)


NIVEL_AGOTADO = 0
NIVEL_CRITICO = 1
NIVEL_BAJO = 2

NIVEL_LABELS = {
    NIVEL_AGOTADO: ('Agotado', 'danger'),
    NIVEL_CRITICO: ('Crítico', 'warning'),
    NIVEL_BAJO: ('Bajo', 'info'),
}


def nivel_stock(stock, stock_minimo):
    if stock is None or stock <= 0:
        return NIVEL_AGOTADO
    if stock_minimo and stock <= stock_minimo / 2:
        return NIVEL_CRITICO
    return NIVEL_BAJO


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


ESTADOS_ABIERTOS = ['PENDIENTE', 'PREPARANDO', 'LISTO']


def pedido_abierto(pedido):
    return pedido.estado in ESTADOS_ABIERTOS


def recalcular_total(pedido):
    total = sum(
        (d.subtotal or 0) for d in pedido.detallepedido_set.all()
    )
    pedido.total = total
    pedido.save()


def dashboard(request):
    hoy = timezone.localdate()
    inicio_hoy = timezone.make_aware(timezone.datetime.combine(hoy, timezone.datetime.min.time()))

    pedidos_hoy = Pedidos.objects.filter(fecha_creacion__gte=inicio_hoy)
    pedidos_abiertos = pedidos_hoy.filter(estado__in=ESTADOS_ABIERTOS)

    total_facturado_hoy = pedidos_hoy.filter(estado='ENTREGADO').aggregate(
        s=Sum('total')
    )['s'] or 0

    stock_critico_qs = productos_con_stock_bajo()
    stock_critico_count = stock_critico_qs.count()
    stock_critico_top = list(stock_critico_qs[:5])

    agotados_count = sum(1 for p in stock_critico_qs if p.nivel == NIVEL_AGOTADO)
    criticos_count = sum(1 for p in stock_critico_qs if p.nivel == NIVEL_CRITICO)
    bajos_count = sum(1 for p in stock_critico_qs if p.nivel == NIVEL_BAJO)

    mesas_ocupadas = Mesas.objects.filter(estado='OCUPADA')
    mesas_libres = Mesas.objects.filter(estado='LIBRE').count()

    ultimos_pedidos = Pedidos.objects.all().order_by('-fecha_creacion')[:10]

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

    if q:
        qs = [p for p in qs if q.lower() in p.nombre.lower()]

    categorias_list = Categorias.objects.all().order_by('nombre')
    if categoria_id:
        try:
            qs = [p for p in qs if p.categoria_id == int(categoria_id)]
        except (ValueError, TypeError):
            categoria_id = ''

    total_productos = len(qs) if isinstance(qs, list) else qs.count()

    return render(request, 'reponer.html', {
        'productos': qs,
        'total_productos': total_productos,
        'modo': modo,
        'q': q,
        'categoria_id': str(categoria_id),
        'categorias': categorias_list,
    })


def reponer_stock(request, producto_id):
    producto = get_object_or_404(Productos, id=producto_id)
    stock_anterior = producto.stock or 0
    next_url = request.GET.get('next') or request.POST.get('next') or ''

    if request.method == 'POST':
        form = reponerStockForm(request.POST)
        if form.is_valid():
            cantidad = form.cleaned_data['cantidad']
            nuevo_minimo = form.cleaned_data.get('nuevo_stock_minimo')

            producto.stock = stock_anterior + cantidad
            if nuevo_minimo is not None:
                producto.stock_minimo = nuevo_minimo
            producto.save()

            messages.success(
                request,
                f'Stock de "{producto.nombre}" actualizado: {stock_anterior} → {producto.stock}.'
            )
            if next_url and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(next_url)
            return redirect('stock_critico')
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
        'next_url': next_url,
    })


def cliente(request):
    cliente = Clientes.objects.all()
    return render(request, 'cliente.html', {'cliente': cliente})


def agregar_cliente(request):
    formulario_cliente = clienteForm(request.POST or None, request.FILES or None)
    if formulario_cliente.is_valid():
        formulario_cliente.save()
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
    if cantidad_pedidos:
        messages.error(
            request,
            f'No se puede eliminar a "{nombre}": tiene {cantidad_pedidos} pedido(s) asociados.'
        )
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
    cerrados_estados = ['ENTREGADO', 'CANCELADO']

    if vista == 'activos':
        qs = Pedidos.objects.filter(estado__in=activos_estados)
    else:
        qs = Pedidos.objects.filter(estado__in=cerrados_estados)

    if estado and estado in (activos_estados + cerrados_estados):
        qs = qs.filter(estado=estado)

    if q:
        if q.isdigit():
            qs = qs.filter(id=int(q))
        else:
            qs = qs.filter(
                Q(cliente__nombre__icontains=q) |
                Q(mesa__numero__icontains=q)
            )

    qs = qs.select_related('mesa', 'cliente').order_by('-fecha_creacion')

    activos_count = Pedidos.objects.filter(estado__in=activos_estados).count()
    cerrados_count = Pedidos.objects.filter(estado__in=cerrados_estados).count()

    page_obj = None
    paginated = False
    if vista == 'historial':
        from django.core.paginator import Paginator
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


def _mesas_para_grid():
    mesas_qs = Mesas.objects.all().order_by('numero')
    mesas = []
    mesas_libres = 0
    mesas_ocupadas = 0
    mesas_reservadas = 0

    for mesa in mesas_qs:
        if mesa.estado == 'OCUPADA':
            mesas_ocupadas += 1
        elif mesa.estado == 'RESERVADA':
            mesas_reservadas += 1
        else:
            mesas_libres += 1

        mesas.append({
            'obj': mesa,
            'id': mesa.id,
            'numero': mesa.numero,
            'estado': mesa.estado,
            'ubicacion': mesa.get_ubicacion_display(),
            'capacidad': mesa.capacidad,
        })

    return mesas, mesas_libres, mesas_ocupadas, mesas_reservadas


def iniciar_pedido(request):
    formulario_inicial = iniciarPedidoForm(request.POST or None)
    if request.method == 'POST' and formulario_inicial.is_valid():
        pedido_nuevo = formulario_inicial.save()

        if pedido_nuevo.mesa:
            pedido_nuevo.mesa.estado = 'OCUPADA'
            pedido_nuevo.mesa.save()

        return redirect('ticket_pedido', pedido_id=pedido_nuevo.id)

    mesas, mesas_libres, mesas_ocupadas, mesas_reservadas = _mesas_para_grid()

    return render(request, 'iniciar_pedido.html', {
        'formulario_inicial': formulario_inicial,
        'mesas': mesas,
        'mesas_libres': mesas_libres,
        'mesas_ocupadas': mesas_ocupadas,
        'mesas_reservadas': mesas_reservadas,
    })


def ticket_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    abierto = pedido_abierto(pedido_actual)
    formulario_pedido = pedidoForm(request.POST or None)
    error_stock = None

    if request.method == 'POST':
        if not abierto:
            messages.error(request, f'El pedido #{pedido_actual.id} está {pedido_actual.estado.lower()}: no se puede modificar.')
            return redirect('ticket_pedido', pedido_id=pedido_actual.id)

        if formulario_pedido.is_valid():
            with transaction.atomic():
                detalle = formulario_pedido.save(commit=False)
                producto = Productos.objects.select_for_update().get(id=detalle.producto_id)
                disponible = producto.stock or 0
                if disponible < detalle.cantidad:
                    error_stock = f"Stock insuficiente de {producto.nombre} (disponible: {disponible})"
                else:
                    producto.stock = disponible - detalle.cantidad
                    producto.save(update_fields=['stock'])

                    # Si el producto ya está en el pedido, se suma a esa línea en vez de abrir otra
                    existente = (
                        pedido_actual.detallepedido_set.select_for_update()
                        .filter(producto_id=producto.id)
                        .order_by('id')
                        .first()
                    )
                    if existente:
                        existente.cantidad += detalle.cantidad
                        existente.subtotal = existente.precio_unitario * existente.cantidad
                        existente.save(update_fields=['cantidad', 'subtotal'])
                    else:
                        detalle.pedido = pedido_actual
                        detalle.precio_unitario = producto.precio
                        detalle.subtotal = detalle.precio_unitario * detalle.cantidad
                        detalle.save()

                    recalcular_total(pedido_actual)
                    return redirect('ticket_pedido', pedido_id=pedido_actual.id)

    detalles = pedido_actual.detallepedido_set.select_related('producto')
    return render(request, 'ticket_pedido.html', {
        'pedido': pedido_actual,
        'detalles': detalles,
        'formulario_pedido': formulario_pedido,
        'error_stock': error_stock,
        'abierto': abierto,
        'estados_cocina': [(e, EstadoPedido(e).label) for e in ESTADOS_ABIERTOS],
    })


def editar_detalle(request, detalle_id):
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    if not pedido_abierto(detalle.pedido):
        messages.error(request, f'El pedido #{detalle.pedido.id} ya está cerrado: no se puede modificar.')
        return redirect('ticket_pedido', pedido_id=detalle.pedido.id)

    cantidad_anterior = detalle.cantidad
    formulario_editar = editarDetalleForm(request.POST or None, instance=detalle)

    if formulario_editar.is_valid():
        with transaction.atomic():
            detalle_editado = formulario_editar.save(commit=False)
            diferencia = detalle_editado.cantidad - cantidad_anterior
            producto = Productos.objects.select_for_update().get(id=detalle_editado.producto_id)
            disponible = producto.stock or 0
            if diferencia > disponible:
                formulario_editar.add_error(
                    'cantidad',
                    f'Stock insuficiente de {producto.nombre}: podés sumar hasta {disponible} más '
                    f'(máximo {cantidad_anterior + disponible}).'
                )
            else:
                producto.stock = disponible - diferencia
                producto.save(update_fields=['stock'])
                detalle_editado.subtotal = detalle_editado.precio_unitario * detalle_editado.cantidad
                detalle_editado.save()

                recalcular_total(detalle.pedido)
                return redirect('ticket_pedido', pedido_id=detalle.pedido.id)

    return render(request, 'editar_detalle.html', {
        'formulario_editar': formulario_editar,
        'detalle': detalle,
    })


@require_POST
def eliminar_detalle(request, detalle_id):
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    pedido_actual = detalle.pedido
    if not pedido_abierto(pedido_actual):
        messages.error(request, f'El pedido #{pedido_actual.id} ya está cerrado: no se puede modificar.')
        return redirect('ticket_pedido', pedido_id=pedido_actual.id)

    with transaction.atomic():
        if detalle.producto_id:
            Productos.objects.filter(id=detalle.producto_id).update(
                stock=Coalesce(F('stock'), 0) + detalle.cantidad
            )
        detalle.delete()
        recalcular_total(pedido_actual)
    return redirect('ticket_pedido', pedido_id=pedido_actual.id)


def _redirect_seguro(request, por_defecto):
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect(por_defecto)


@require_POST
def cambiar_estado_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    por_defecto = reverse('ticket_pedido', args=[pedido_actual.id])

    if not pedido_abierto(pedido_actual):
        messages.warning(request, f'El pedido #{pedido_actual.id} ya está {pedido_actual.estado.lower()}.')
        return _redirect_seguro(request, por_defecto)

    nuevo = request.POST.get('estado')
    if nuevo not in ESTADOS_ABIERTOS:
        messages.error(request, 'Estado inválido. Para entregar o cancelar usá los botones correspondientes.')
        return _redirect_seguro(request, por_defecto)

    if nuevo != pedido_actual.estado:
        pedido_actual.estado = nuevo
        pedido_actual.save(update_fields=['estado'])
        messages.success(request, f'Pedido #{pedido_actual.id}: {pedido_actual.get_estado_display()}.')
    return _redirect_seguro(request, por_defecto)


@require_POST
def cerrar_pedido(request, pedido_id):
    pedido_actual = get_object_or_404(Pedidos, id=pedido_id)
    if not pedido_abierto(pedido_actual):
        messages.warning(request, f'El pedido #{pedido_actual.id} ya estaba {pedido_actual.estado.lower()}.')
        return redirect('pedido')
    pedido_actual.fecha_cierre = timezone.now()
    pedido_actual.estado = 'ENTREGADO'
    pedido_actual.save()

    if pedido_actual.mesa:
        pedido_actual.mesa.estado = 'LIBRE'
        pedido_actual.mesa.save()

    return redirect('pedido')

@require_POST
def cancelar_pedido(request, pedido_id):
    with transaction.atomic():
        pedido_actual = get_object_or_404(Pedidos.objects.select_for_update(), id=pedido_id)
        if not pedido_abierto(pedido_actual):
            messages.warning(
                request,
                f'El pedido #{pedido_actual.id} ya estaba {pedido_actual.estado.lower()}: no se repuso stock.'
            )
            return redirect('pedido')

        for detalle in pedido_actual.detallepedido_set.all():
            if detalle.producto_id:
                Productos.objects.filter(id=detalle.producto_id).update(
                    stock=Coalesce(F('stock'), 0) + detalle.cantidad
                )

        pedido_actual.fecha_cierre = timezone.now()
        pedido_actual.estado = 'CANCELADO'
        pedido_actual.save()

        if pedido_actual.mesa:
            pedido_actual.mesa.estado = 'LIBRE'
            pedido_actual.mesa.save()

    messages.info(request, f'Pedido #{pedido_actual.id} cancelado y stock repuesto.')
    return redirect('pedido')

def producto(request):
    categorias = Categorias.objects.prefetch_related(
        Prefetch(
            'productos_set',
            queryset=Productos.objects.filter(activo=True).order_by('nombre')
        )
    ).order_by('nombre')

    # Productos sin categoría asignada (categoria puede ser null)
    productos_sin_categoria = Productos.objects.filter(
        categoria__isnull=True, activo=True
    ).order_by('nombre')

    return render(request, 'producto.html', {
        'categorias': categorias,
        'productos_sin_categoria': productos_sin_categoria,
    })

def analytics_view(request):
    try:
        dias = int(request.GET.get('dias', 30))
    except (TypeError, ValueError):
        dias = 30
    dias = max(1, min(dias, 365))
    df = obtener_dataframe_ventas(dias=dias)

    if df.empty:
        contexto = {'sin_datos': True, 'dias': dias}
        return render(request, 'analytics.html', contexto)

    contexto = {
        'sin_datos': False,
        'dias': dias,
        'resumen': resumen_general(df, dias),
        'ventas_por_dia_json': json.dumps(ventas_por_dia(df)),
        'top_productos_json': json.dumps(top_productos(df)),
        'ventas_categoria_json': json.dumps(ventas_por_categoria(df)),
        'ventas_hora_json': json.dumps(ventas_por_hora(df)),
        'ventas_tipo_json': json.dumps(ventas_por_tipo(df)),
    }
    return render(request, 'analytics.html', contexto)
