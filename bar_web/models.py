from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models, transaction
from django.db.models import F, Q, Sum
from django.utils import timezone


class ErrorDelBar(Exception):
    pass


class PedidoCerrado(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} ya está {pedido.get_estado_display().lower()}: no se puede modificar.')


class StockInsuficiente(ErrorDelBar):
    def __init__(self, producto, disponible):
        super().__init__(f'Stock insuficiente de {producto.nombre} (disponible: {disponible})')


class ReservaNoActiva(ErrorDelBar):
    def __init__(self, reserva):
        super().__init__(f'La reserva de {reserva.nombre} ya está {reserva.get_estado_display().lower()}.')


class EstadoInvalido(ErrorDelBar):
    def __init__(self, estado):
        super().__init__(f'"{estado}" no es un estado válido. Para entregar o cancelar usá sus botones.')


class CajaCerrada(ErrorDelBar):
    def __init__(self):
        super().__init__('No hay una caja abierta: abrila desde Caja para poder cobrar.')


class CajaYaAbierta(ErrorDelBar):
    def __init__(self, caja):
        super().__init__(f'Ya hay una caja abierta (#{caja.id}): cerrala antes de abrir otra.')


class NadaParaComandar(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} no tiene productos nuevos para mandar a la cocina.')


class PedidoSinProductos(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} no tiene productos: cargale algo o cancelalo.')


class MesaOcupada(ErrorDelBar):
    def __init__(self, mesa):
        super().__init__(f'La mesa {mesa.numero} todavía está ocupada: cobrá ese pedido o cambiá la mesa de la reserva.')


class PromocionEnUso(ErrorDelBar):
    def __init__(self, promocion):
        super().__init__(f'"{promocion}" está en un pedido sin cobrar: desactivala ahora y eliminala después de cobrarlo.')


class AnchoDelPapel(models.IntegerChoices):
    ANGOSTO = 58, '58 mm'
    COMUN = 80, '80 mm'


class Configuracion(models.Model):
    nombre_del_bar = models.CharField(max_length=100, default='Contracultura Bar')
    direccion = models.CharField(max_length=200, blank=True)
    telefono = models.CharField(max_length=50, blank=True)
    pie_del_ticket = models.CharField(max_length=200, default='¡Gracias por venir!')
    ancho_del_papel = models.PositiveSmallIntegerField(choices=AnchoDelPapel.choices, default=AnchoDelPapel.COMUN)
    imprimir_ticket_al_cobrar = models.BooleanField(default=False)
    imprimir_comanda_al_enviar = models.BooleanField(default=False)

    def __str__(self):
        return 'Configuración'

    @classmethod
    def actual(cls):
        configuracion, _ = cls.objects.get_or_create(id=1)
        return configuracion


class EstadoCaja(models.TextChoices):
    ABIERTA = 'ABIERTA', 'Abierta'
    CERRADA = 'CERRADA', 'Cerrada'


class MedioDePago(models.TextChoices):
    EFECTIVO = 'EFECTIVO', 'Efectivo'
    DEBITO = 'DEBITO', 'Débito'
    CREDITO = 'CREDITO', 'Crédito'
    TRANSFERENCIA = 'TRANSFERENCIA', 'Transferencia'
    QR = 'QR', 'QR / Mercado Pago'


class TipoMovimientoCaja(models.TextChoices):
    VENTA = 'VENTA', 'Venta'
    INGRESO = 'INGRESO', 'Ingreso'
    EGRESO = 'EGRESO', 'Egreso'


class Cajas(models.Model):
    fecha_apertura = models.DateTimeField(default=timezone.now)
    fecha_cierre = models.DateTimeField(blank=True, null=True)
    monto_inicial = models.DecimalField(max_digits=10, decimal_places=2)
    efectivo_esperado = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    monto_final = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    estado = models.CharField(max_length=7, choices=EstadoCaja.choices, default=EstadoCaja.ABIERTA)
    observaciones = models.TextField(blank=True, null=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True)

    class Meta:
        ordering = ['-fecha_apertura']

    def __str__(self):
        return f"Caja #{self.id}"

    @classmethod
    def caja_abierta(cls):
        caja = cls.objects.filter(estado=EstadoCaja.ABIERTA).first()
        if caja is None:
            raise CajaCerrada()
        return caja

    @classmethod
    def hay_una_abierta(cls):
        return cls.objects.filter(estado=EstadoCaja.ABIERTA).exists()

    @classmethod
    @transaction.atomic
    def abrir(cls, monto_inicial, usuario):
        caja_existente = cls.objects.filter(estado=EstadoCaja.ABIERTA).first()
        if caja_existente:
            raise CajaYaAbierta(caja_existente)
        return cls.objects.create(monto_inicial=monto_inicial, usuario=usuario)

    @property
    def abierta(self):
        return self.estado == EstadoCaja.ABIERTA

    def verificar_abierta(self):
        self.refresh_from_db()
        if not self.abierta:
            raise CajaCerrada()

    @transaction.atomic
    def _registrar(self, tipo, monto, medio_de_pago, descripcion, usuario=None, pedido=None):
        self.verificar_abierta()
        return self.movimientoscaja_set.create(
            tipo=tipo, monto=monto, medio_de_pago=medio_de_pago,
            descripcion=descripcion, usuario=usuario, pedido=pedido,
        )

    def cobrar_pedido(self, pedido, medio_de_pago, usuario=None):
        return self._registrar(TipoMovimientoCaja.VENTA, pedido.total, medio_de_pago, f'Pedido #{pedido.id}', usuario, pedido)

    def registrar_ingreso(self, monto, medio_de_pago, descripcion, usuario=None):
        return self._registrar(TipoMovimientoCaja.INGRESO, monto, medio_de_pago, descripcion, usuario)

    def registrar_egreso(self, monto, medio_de_pago, descripcion, usuario=None):
        return self._registrar(TipoMovimientoCaja.EGRESO, -monto, medio_de_pago, descripcion, usuario)

    def total_por_medio_de_pago(self):
        totales = dict.fromkeys(MedioDePago.values, Decimal(0))
        totales.update(
            self.movimientoscaja_set.order_by().values_list('medio_de_pago').annotate(total=Sum('monto'))
        )
        return totales

    def resumen_por_medio_de_pago(self):
        totales = self.total_por_medio_de_pago()
        return [(etiqueta, totales[medio]) for medio, etiqueta in MedioDePago.choices]

    def total_ventas(self):
        return self.movimientoscaja_set.filter(tipo=TipoMovimientoCaja.VENTA).aggregate(suma=Sum('monto'))['suma'] or 0

    def calcular_efectivo_esperado(self):
        return self.monto_inicial + self.total_por_medio_de_pago()[MedioDePago.EFECTIVO]

    @property
    def diferencia(self):
        return self.monto_final - self.efectivo_esperado

    @transaction.atomic
    def cerrar(self, efectivo_contado, observaciones=''):
        self.verificar_abierta()
        self.efectivo_esperado = self.calcular_efectivo_esperado()
        self.monto_final = efectivo_contado
        self.observaciones = observaciones.strip()
        self.fecha_cierre = timezone.now()
        self.estado = EstadoCaja.CERRADA
        self.save()


class IconosCategoria(models.TextChoices):
    CERVEZAS_ARTESANALES = '🍺', 'Cerveza Artesanal'
    CERVEZAS_INDUSTRIALES = '🍻', 'Cerveza Industrial'
    TRAGOS = '🍸', 'Trago'
    BURGUERS = '🍔', 'Hamburguesa'
    PA_PICAR = '🍟', 'Entrada'
    PIZZAS = '🍕', 'Pizza'
    VINOS = '🍷', 'Vino'
    CAFE = '☕', 'Café'
    BEBIDA_FRIA = '🥤', 'Bebida Fria'
    COSAS_RICAS = '🥐', 'Cosas Ricas'
    ALMUERZOS = '🍞', 'Almuerzos'
    PROMOS = '💡', 'Promos'


class Categorias(models.Model):
    nombre = models.CharField(unique=True, max_length=50)
    descripcion = models.TextField(blank=True, null=True)
    icono = models.CharField(max_length=5, choices=IconosCategoria, default=IconosCategoria.CERVEZAS_ARTESANALES)

    def __str__(self):
        return f"{self.nombre} {self.icono} "


class Clientes(models.Model):
    PUNTOS_POR_PEDIDO = 1

    nombre = models.CharField(max_length=100)
    telefono = models.CharField(max_length=20, blank=True, null=True)
    puntos = models.IntegerField(blank=True, null=True, default=0)
    fecha_registro = models.DateTimeField(auto_now_add=True, blank=True, null=True)

    def __str__(self):
        return self.nombre

    def sumar_puntos_por_pedido(self):
        self.puntos = (self.puntos or 0) + Clientes.PUNTOS_POR_PEDIDO
        self.save()

    def recalcular_puntos(self):
        pedidos_entregados = self.pedidos_set.filter(estado=EstadoPedido.ENTREGADO).count()
        self.puntos = pedidos_entregados * Clientes.PUNTOS_POR_PEDIDO
        self.save()


class EstadoPedido(models.TextChoices):
    PENDIENTE = 'PENDIENTE'
    PREPARANDO = 'PREPARANDO'
    LISTO = 'LISTO'
    CANCELADO = 'CANCELADO'
    ENTREGADO = 'ENTREGADO'


ESTADOS_ABIERTOS = frozenset({EstadoPedido.PENDIENTE, EstadoPedido.PREPARANDO, EstadoPedido.LISTO})
ESTADOS_CERRADOS = frozenset({EstadoPedido.ENTREGADO, EstadoPedido.CANCELADO})

SIGUIENTE_ESTADO = {
    EstadoPedido.PENDIENTE: EstadoPedido.PREPARANDO,
    EstadoPedido.PREPARANDO: EstadoPedido.LISTO,
}


class TipoMovimiento(models.TextChoices):
    VENTA = 'VENTA', 'Venta'
    DEVOLUCION = 'DEVOLUCION', 'Devolución'
    REPOSICION = 'REPOSICION', 'Reposición'
    PERDIDA = 'PERDIDA', 'Pérdida'
    AJUSTE = 'AJUSTE', 'Ajuste por conteo'


class EstadoMesa(models.TextChoices):
    LIBRE = 'LIBRE'
    OCUPADA = 'OCUPADA'
    RESERVADA = 'RESERVADA'


class UbicacionMesa(models.TextChoices):
    INTERIOR = 'INTERIOR'
    AFUERA = 'AFUERA'
    BARRA = 'BARRA'
    EXTERIOR = 'EXTERIOR'
    SILLON = 'SILLON'


class Mesas(models.Model):
    numero = models.IntegerField(unique=True)
    capacidad = models.IntegerField(blank=True, null=True, default=4)
    ubicacion = models.CharField(max_length=20, choices=UbicacionMesa.choices, default=UbicacionMesa.INTERIOR)
    estado = models.CharField(max_length=20, choices=EstadoMesa.choices, default=EstadoMesa.LIBRE)

    def __str__(self):
        return f"Mesa N° {self.numero}"

    def ocupar(self):
        self.estado = EstadoMesa.OCUPADA
        self.save()

    def liberar(self):
        self.estado = EstadoMesa.LIBRE
        self.save()


class TipoPedido(models.TextChoices):
    MESA = 'MESA'
    BARRA = 'BARRA'
    PARA_LLEVAR = 'PARA LLEVAR'


class EstadoReserva(models.TextChoices):
    ACTIVA = 'ACTIVA', 'Activa'
    CUMPLIDA = 'CUMPLIDA', 'Cumplida'
    CANCELADA = 'CANCELADA', 'Cancelada'
    VENCIDA = 'VENCIDA', 'No vino'


class Reservas(models.Model):
    ANTICIPACION = timedelta(hours=1)
    TOLERANCIA = timedelta(minutes=30)
    DURACION = timedelta(hours=2)

    mesa = models.ForeignKey(Mesas, models.CASCADE)
    nombre = models.CharField(max_length=100)
    telefono = models.CharField(max_length=20, blank=True)
    personas = models.PositiveSmallIntegerField(default=2)
    fecha_hora = models.DateTimeField()
    observaciones = models.TextField(blank=True)
    estado = models.CharField(max_length=10, choices=EstadoReserva.choices, default=EstadoReserva.ACTIVA)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['fecha_hora']

    def __str__(self):
        return f'Reserva de {self.nombre} - Mesa {self.mesa.numero} - {timezone.localtime(self.fecha_hora):%d/%m %H:%M}'

    @property
    def activa(self):
        return self.estado == EstadoReserva.ACTIVA

    @property
    def dia(self):
        return timezone.localtime(self.fecha_hora).date()

    @property
    def texto_para_pedido(self):
        partes = [f'Reserva de {self.nombre} ({self.personas} personas)', self.observaciones]
        return ' - '.join(parte for parte in partes if parte)

    @classmethod
    def actualizar_estado_mesas(cls):
        ahora = timezone.now()

        cls.objects.filter(estado=EstadoReserva.ACTIVA, fecha_hora__lt=ahora - cls.TOLERANCIA).update(
            estado=EstadoReserva.VENCIDA
        )

        mesas_con_reserva_cerca = cls.objects.filter(
            estado=EstadoReserva.ACTIVA, fecha_hora__lte=ahora + cls.ANTICIPACION,
        ).values('mesa_id')

        Mesas.objects.filter(estado=EstadoMesa.LIBRE, id__in=mesas_con_reserva_cerca).update(estado=EstadoMesa.RESERVADA)
        Mesas.objects.filter(estado=EstadoMesa.RESERVADA).exclude(id__in=mesas_con_reserva_cerca).update(estado=EstadoMesa.LIBRE)

    @transaction.atomic
    def _cerrar(self, estado_final):
        self.refresh_from_db()
        if not self.activa:
            raise ReservaNoActiva(self)
        self.estado = estado_final
        self.save()
        Reservas.actualizar_estado_mesas()

    def cumplir(self):
        if self.mesa.estado == EstadoMesa.OCUPADA:
            raise MesaOcupada(self.mesa)
        self._cerrar(EstadoReserva.CUMPLIDA)

    def cancelar(self):
        self._cerrar(EstadoReserva.CANCELADA)


class Pedidos(models.Model):
    mesa = models.ForeignKey(Mesas, models.PROTECT, blank=True, null=True)
    cliente = models.ForeignKey(Clientes, models.PROTECT, blank=True, null=True)
    estado = models.CharField(max_length=20, choices=EstadoPedido.choices, default=EstadoPedido.PENDIENTE)
    tipo = models.CharField(max_length=11, choices=TipoPedido.choices, default=TipoPedido.MESA)
    total = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True, default=0)
    observaciones = models.TextField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    fecha_cierre = models.DateTimeField(blank=True, null=True)

    def __str__(self):
        return f"Pedido #{self.id}"

    @property
    def abierto(self):
        return self.estado in ESTADOS_ABIERTOS

    @property
    def siguiente_estado(self):
        return SIGUIENTE_ESTADO.get(self.estado)

    def verificar_abierto(self):
        self.refresh_from_db()
        if not self.abierto:
            raise PedidoCerrado(self)

    def recalcular_total(self):
        self.total = self.detallepedido_set.aggregate(suma=Sum('subtotal'))['suma'] or 0
        self.save()

    @transaction.atomic
    def agregar_producto(self, producto, cantidad):
        self.verificar_abierto()
        producto.descontar_stock(cantidad, pedido=self)

        promocion = Promocion.vigente_para(producto)
        detalle = self.detallepedido_set.filter(
            producto=producto, promocion=promocion, precio_unitario=producto.precio,
        ).first() or DetallePedido(
            pedido=self, producto=producto, cantidad=0, precio_unitario=producto.precio, costo_unitario=producto.costo,
            promocion=promocion,
        )
        detalle.cantidad += cantidad
        detalle.calcular_subtotal()
        detalle.save()
        self.recalcular_total()

    @transaction.atomic
    def actualizar_observaciones(self, texto):
        self.verificar_abierto()
        self.observaciones = texto.strip()
        self.save()

    @transaction.atomic
    def cambiar_estado(self, estado_nuevo):
        self.verificar_abierto()
        if estado_nuevo not in ESTADOS_ABIERTOS:
            raise EstadoInvalido(estado_nuevo)
        self.estado = estado_nuevo
        self.save()

    def _finalizar(self, estado_final):
        self.estado = estado_final
        self.fecha_cierre = timezone.now()
        self.save()
        if self.mesa:
            self.mesa.liberar()

    @transaction.atomic
    def entregar(self):
        self.verificar_abierto()
        self._finalizar(EstadoPedido.ENTREGADO)
        if self.cliente:
            self.cliente.sumar_puntos_por_pedido()

    @property
    def total_descuentos(self):
        return self.detallepedido_set.aggregate(suma=Sum('descuento'))['suma'] or 0

    @property
    def cobro(self):
        return self.movimientoscaja_set.filter(tipo=TipoMovimientoCaja.VENTA).first()

    @property
    def unidades_sin_comandar(self):
        return self.detallepedido_set.filter(cantidad__gt=F('cantidad_comandada')).aggregate(
            unidades=Sum(F('cantidad') - F('cantidad_comandada'))
        )['unidades'] or 0

    @transaction.atomic
    def enviar_comanda(self):
        self.verificar_abierto()
        lineas_nuevas = [
            (detalle.producto, detalle.cantidad - detalle.cantidad_comandada)
            for detalle in self.detallepedido_set.filter(cantidad__gt=F('cantidad_comandada')).select_related('producto')
        ]
        if not lineas_nuevas:
            raise NadaParaComandar(self)
        self.detallepedido_set.update(cantidad_comandada=F('cantidad'))
        return lineas_nuevas

    @transaction.atomic
    def cobrar(self, medio_de_pago, usuario=None):
        caja = Cajas.caja_abierta()
        self.verificar_abierto()
        if not self.detallepedido_set.exists():
            raise PedidoSinProductos(self)
        self.entregar()
        caja.cobrar_pedido(self, medio_de_pago, usuario)

    @transaction.atomic
    def cancelar(self):
        self.verificar_abierto()
        for detalle in self.detallepedido_set.filter(producto__isnull=False).select_related('producto'):
            detalle.producto.devolver_stock(detalle.cantidad, pedido=self)
        self._finalizar(EstadoPedido.CANCELADO)


class Productos(models.Model):
    nombre = models.CharField(max_length=100)
    categoria = models.ForeignKey(Categorias, models.PROTECT, blank=True, null=True)
    precio = models.DecimalField(max_digits=10, decimal_places=2)
    costo = models.DecimalField(max_digits=10, decimal_places=2)
    stock = models.IntegerField(blank=True, null=True, default=0)
    stock_minimo = models.IntegerField(blank=True, null=True, default=5)
    descripcion = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True, blank=True, null=True)

    def __str__(self):
        return self.nombre

    @transaction.atomic
    def _mover_stock(self, cantidad, tipo, pedido=None, motivo=''):
        if cantidad == 0:
            return
        self.refresh_from_db(fields=['stock'])
        self.stock = (self.stock or 0) + cantidad
        self.save(update_fields=['stock'])
        MovimientosInventario.objects.create(
            producto=self,
            tipo=tipo,
            cantidad=cantidad,
            stock_resultante=self.stock,
            costo_unitario=self.costo,
            pedido=pedido,
            motivo=motivo,
        )

    def _verificar_disponible(self, cantidad):
        self.refresh_from_db(fields=['stock'])
        disponible = self.stock or 0
        if cantidad > disponible:
            raise StockInsuficiente(self, disponible)

    @transaction.atomic
    def descontar_stock(self, cantidad, pedido=None):
        self._verificar_disponible(cantidad)
        self._mover_stock(-cantidad, TipoMovimiento.VENTA, pedido=pedido)

    def devolver_stock(self, cantidad, pedido=None):
        self._mover_stock(cantidad, TipoMovimiento.DEVOLUCION, pedido=pedido)

    def reponer(self, cantidad, motivo=''):
        self._mover_stock(cantidad, TipoMovimiento.REPOSICION, motivo=motivo)

    @transaction.atomic
    def registrar_perdida(self, cantidad, motivo):
        self._verificar_disponible(cantidad)
        self._mover_stock(-cantidad, TipoMovimiento.PERDIDA, motivo=motivo)

    @transaction.atomic
    def ajustar_a_conteo(self, stock_contado, motivo):
        self.refresh_from_db(fields=['stock'])
        self._mover_stock(stock_contado - (self.stock or 0), TipoMovimiento.AJUSTE, motivo=motivo)

    def alternar_activo(self):
        self.activo = not self.activo
        self.save()


class TipoPromocion(models.TextChoices):
    PRECIO_FIJO = 'PRECIO_FIJO', 'Precio fijo'
    DOS_POR_UNO = 'DOS_POR_UNO', '2x1 (mismo producto)'


class DiaDeLaSemana(models.IntegerChoices):
    LUNES = 0, 'Lunes'
    MARTES = 1, 'Martes'
    MIERCOLES = 2, 'Miércoles'
    JUEVES = 3, 'Jueves'
    VIERNES = 4, 'Viernes'
    SABADO = 5, 'Sábado'
    DOMINGO = 6, 'Domingo'


class Promocion(models.Model):
    nombre = models.CharField(max_length=100)
    tipo = models.CharField(max_length=11, choices=TipoPromocion.choices)
    precio_fijo = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    categorias = models.ManyToManyField(Categorias, blank=True)
    productos = models.ManyToManyField(Productos, blank=True)
    dias = models.CharField(max_length=13, default='0,1,2,3,4,5,6')
    hora_desde = models.TimeField()
    hora_hasta = models.TimeField()
    activa = models.BooleanField(default=True)

    class Meta:
        ordering = ['nombre']

    def __str__(self):
        return self.nombre

    @property
    def dias_elegidos(self):
        return frozenset(int(dia) for dia in self.dias.split(',') if dia)

    @property
    def texto_de_dias(self):
        nombres_de_dias = [etiqueta for dia, etiqueta in DiaDeLaSemana.choices if dia in self.dias_elegidos]
        return {7: 'Todos los días'}.get(len(nombres_de_dias), ', '.join(nombres_de_dias))

    def esta_vigente(self, momento=None):
        momento_local = timezone.localtime(momento or timezone.now())
        hora = momento_local.time()
        dia_de_hoy = momento_local.weekday()
        dia_de_ayer = (dia_de_hoy - 1) % 7
        cruza_la_medianoche = self.hora_hasta <= self.hora_desde
        empezo_hoy = dia_de_hoy in self.dias_elegidos and hora >= self.hora_desde
        empezo_ayer = dia_de_ayer in self.dias_elegidos and hora < self.hora_hasta
        dentro_del_horario = {
            False: empezo_hoy and hora < self.hora_hasta,
            True: empezo_hoy or empezo_ayer,
        }[cruza_la_medianoche]
        return self.activa and dentro_del_horario

    @classmethod
    def vigentes_ahora(cls):
        promociones_activas = cls.objects.filter(activa=True).prefetch_related('categorias', 'productos')
        return [promocion for promocion in promociones_activas if promocion.esta_vigente()]

    def incluye(self, producto):
        return producto in self.productos.all() or producto.categoria in self.categorias.all()

    @classmethod
    def vigente_para(cls, producto, momento=None):
        promociones_del_producto = cls.objects.filter(activa=True).filter(
            Q(productos=producto) | Q(categorias=producto.categoria_id)
        ).distinct()
        return next((promocion for promocion in promociones_del_producto if promocion.esta_vigente(momento)), None)

    def _descuento_precio_fijo(self, precio_unitario, cantidad):
        return max(precio_unitario - self.precio_fijo, 0) * cantidad

    def _descuento_dos_por_uno(self, precio_unitario, cantidad):
        return precio_unitario * (cantidad // 2)

    def descuento_para(self, precio_unitario, cantidad):
        calcular_descuento = {
            TipoPromocion.PRECIO_FIJO: self._descuento_precio_fijo,
            TipoPromocion.DOS_POR_UNO: self._descuento_dos_por_uno,
        }[self.tipo]
        return calcular_descuento(precio_unitario, cantidad)

    def alternar_activa(self):
        self.activa = not self.activa
        self.save()

    @transaction.atomic
    def eliminar(self):
        if self.detallepedido_set.filter(pedido__estado__in=ESTADOS_ABIERTOS).exists():
            raise PromocionEnUso(self)
        self.delete()


class DetallePedido(models.Model):
    pedido = models.ForeignKey(Pedidos, models.CASCADE, blank=True, null=True)
    producto = models.ForeignKey(Productos, models.PROTECT, blank=True, null=True)
    cantidad = models.IntegerField()
    cantidad_comandada = models.IntegerField(default=0)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    costo_unitario = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    promocion = models.ForeignKey(Promocion, models.SET_NULL, blank=True, null=True)
    descuento = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    estado = models.CharField(max_length=20, choices=EstadoPedido.choices, default=EstadoPedido.PENDIENTE)

    @property
    def importe_sin_descuento(self):
        return self.precio_unitario * self.cantidad

    def calcular_subtotal(self):
        self.descuento = self.promocion.descuento_para(self.precio_unitario, self.cantidad) if self.promocion else 0
        self.subtotal = self.precio_unitario * self.cantidad - self.descuento

    @transaction.atomic
    def cambiar_cantidad(self, cantidad_nueva):
        self.refresh_from_db()
        self.pedido.verificar_abierto()
        diferencia = cantidad_nueva - self.cantidad

        mover_stock = {True: self.producto.descontar_stock, False: self.producto.devolver_stock}[diferencia > 0]
        mover_stock(abs(diferencia), pedido=self.pedido)

        self.cantidad = cantidad_nueva
        self.cantidad_comandada = min(self.cantidad_comandada, cantidad_nueva)
        self.calcular_subtotal()
        self.save()
        self.pedido.recalcular_total()

    @transaction.atomic
    def quitar(self):
        self.refresh_from_db()
        self.pedido.verificar_abierto()
        if self.producto:
            self.producto.devolver_stock(self.cantidad, pedido=self.pedido)
        self.delete()
        self.pedido.recalcular_total()


class MovimientosCaja(models.Model):
    caja = models.ForeignKey(Cajas, models.CASCADE)
    tipo = models.CharField(max_length=8, choices=TipoMovimientoCaja.choices)
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    medio_de_pago = models.CharField(max_length=13, choices=MedioDePago.choices, default=MedioDePago.EFECTIVO)
    descripcion = models.CharField(max_length=200)
    pedido = models.ForeignKey(Pedidos, models.SET_NULL, blank=True, null=True)
    referencia = models.CharField(max_length=50, blank=True, null=True)
    fecha_movimiento = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True)

    class Meta:
        ordering = ['-fecha_movimiento', '-id']

    def __str__(self):
        return f'{self.get_tipo_display()} ${self.monto} ({self.get_medio_de_pago_display()})'


class MovimientosInventario(models.Model):
    producto = models.ForeignKey(Productos, models.PROTECT)
    tipo = models.CharField(max_length=20, choices=TipoMovimiento.choices)
    cantidad = models.IntegerField()
    stock_resultante = models.IntegerField(blank=True, null=True)
    pedido = models.ForeignKey(Pedidos, models.SET_NULL, blank=True, null=True)
    motivo = models.CharField(max_length=200, blank=True, null=True)
    costo_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    fecha = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    usuario_id = models.IntegerField(blank=True, null=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def __str__(self):
        return f'{self.get_tipo_display()} {self.cantidad:+d} {self.producto}'

    @property
    def costo_total(self):
        return abs(self.cantidad) * self.costo_unitario