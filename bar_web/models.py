from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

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


class EstadoModificado(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} ya estaba en {pedido.get_estado_display().lower()}: la pantalla estaba desactualizada.')


class CajaCerrada(ErrorDelBar):
    def __init__(self):
        super().__init__('No hay una caja abierta: abrila desde Caja para poder cobrar.')


class CajaYaAbierta(ErrorDelBar):
    def __init__(self, caja):
        super().__init__(f'Ya hay una caja abierta (#{caja.id}): cerrala antes de abrir otra.')


class NadaParaComandar(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} no tiene productos nuevos para la comanda.')


class PedidoSinProductos(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} no tiene productos: cargale algo o cancelalo.')


class MesaOcupada(ErrorDelBar):
    def __init__(self, mesa):
        super().__init__(f'La mesa {mesa.numero} todavía está ocupada: cobrá ese pedido o cambiá la mesa de la reserva.')


class MesaNoDisponible(ErrorDelBar):
    def __init__(self, mesa):
        super().__init__(f'La mesa {mesa.numero} no está libre ({mesa.get_estado_display().lower()}).')


class MismoPedido(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} no se puede juntar con sí mismo.')


class MontoInvalido(ErrorDelBar):
    def __init__(self):
        super().__init__('El monto a cobrar tiene que ser mayor a cero y no puede superar lo que falta pagar.')


class CuentaModificada(ErrorDelBar):
    def __init__(self):
        super().__init__('La cuenta cambió mientras la tenías abierta: revisá lo que falta pagar y volvé a cobrar.')


class UnidadesYaPagadas(ErrorDelBar):
    def __init__(self, detalle):
        super().__init__(f'{detalle.producto} ya tiene {detalle.cantidad_pagada} pagado: devolvé los pagos para poder cambiarlo.')


class PagosSuperanElTotal(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} ya tiene cobrado más que ese total: devolvé los pagos para poder cambiarlo.')


class PagoNoDevolvible(ErrorDelBar):
    def __init__(self):
        super().__init__('Ese pago ya se devolvió o no es de este pedido.')


class PreciosModificados(ErrorDelBar):
    def __init__(self):
        super().__init__('Los precios cambiaron desde la vista previa: revisala de nuevo antes de aplicar.')


class PedidoConPagos(ErrorDelBar):
    def __init__(self, pedido):
        super().__init__(f'El pedido #{pedido.id} ya tiene pagos: devolvelos antes de cancelarlo.')


class PromocionEnUso(ErrorDelBar):
    def __init__(self, promocion):
        super().__init__(f'"{promocion}" está en un pedido sin cobrar: desactivala ahora y eliminala después de cobrarlo.')


class Rol(models.TextChoices):
    MOZO = 'MOZO', 'Mozo'
    COCINA = 'COCINA', 'Cocina'
    CAJERO = 'CAJERO', 'Cajero'
    ENCARGADO = 'ENCARGADO', 'Encargado'


class Perfil(models.Model):
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, models.CASCADE)
    rol = models.CharField(max_length=9, choices=Rol.choices, default=Rol.MOZO)

    def __str__(self):
        return f'{self.usuario} ({self.get_rol_display()})'

    @classmethod
    def rol_de(cls, usuario):
        if usuario.is_superuser:
            return Rol.ENCARGADO
        perfil = cls.objects.filter(usuario_id=usuario.pk).first() or cls()
        return Rol(perfil.rol)

    @classmethod
    def asignar(cls, usuario, rol):
        cls.objects.update_or_create(usuario=usuario, defaults={'rol': rol})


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
    cerrada_por = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True, related_name='cajas_cerradas')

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

    def cobrar_pedido(self, pedido, monto, medio_de_pago, usuario=None):
        return self._registrar(TipoMovimientoCaja.VENTA, monto, medio_de_pago, f'Pedido #{pedido.id}', usuario, pedido)

    def devolver_pago(self, pedido, monto, medio_de_pago, usuario=None):
        descripcion = f'Devolución del pedido #{pedido.id}'
        return self._registrar(TipoMovimientoCaja.VENTA, -monto, medio_de_pago, descripcion, usuario, pedido)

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
    def cerrar(self, efectivo_contado, observaciones='', usuario=None):
        self.verificar_abierta()
        self.efectivo_esperado = self.calcular_efectivo_esperado()
        self.monto_final = efectivo_contado
        self.observaciones = observaciones.strip()
        self.fecha_cierre = timezone.now()
        self.cerrada_por = usuario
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
ESTADOS_EN_COCINA = frozenset({EstadoPedido.PENDIENTE, EstadoPedido.PREPARANDO, EstadoPedido.ENTREGADO})
ESTADOS_CERRADOS = frozenset({EstadoPedido.ENTREGADO, EstadoPedido.CANCELADO})

SIGUIENTE_ESTADO = {
    EstadoPedido.PENDIENTE: EstadoPedido.PREPARANDO,
    EstadoPedido.PREPARANDO: EstadoPedido.LISTO,
}

ORDEN_DE_PREPARACION = [EstadoPedido.PENDIENTE, EstadoPedido.PREPARANDO, EstadoPedido.LISTO]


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

    def ocupar_si_esta_libre(self):
        self.refresh_from_db()
        if self.estado != EstadoMesa.LIBRE:
            raise MesaNoDisponible(self)
        self.ocupar()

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
    entro_a_cocina = models.DateTimeField(blank=True, null=True)
    abierto_por = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True, related_name='pedidos_abiertos')
    cerrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True, related_name='pedidos_cerrados')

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
        if self.falta_pagar < 0:
            raise PagosSuperanElTotal(self)
        self._actualizar_segun_cocina()
        self.save()

    @classmethod
    def en_cocina(cls):
        return cls.objects.filter(estado__in=ESTADOS_EN_COCINA, entro_a_cocina__isnull=False).select_related(
            'mesa', 'abierto_por',
        ).order_by('entro_a_cocina', 'id')

    @property
    def detalles_para_preparar(self):
        return self.detallepedido_set.filter(cantidad__gt=F('cantidad_lista')).select_related('producto').order_by('id')

    def _actualizar_segun_cocina(self):
        if self.detalles_para_preparar.exists():
            self.entro_a_cocina = self.entro_a_cocina or timezone.now()
            self.estado = {EstadoPedido.LISTO: EstadoPedido.PENDIENTE}.get(self.estado, self.estado)
            return
        self.entro_a_cocina = None
        if self.abierto and self.detallepedido_set.exists():
            self.estado = EstadoPedido.LISTO

    @transaction.atomic
    def marcar_preparado(self, cantidades_en_pantalla):
        self.refresh_from_db()
        if self.estado == EstadoPedido.CANCELADO:
            raise PedidoCerrado(self)
        for detalle in self.detalles_para_preparar.filter(id__in=cantidades_en_pantalla):
            detalle.marcar_lista(cantidades_en_pantalla[detalle.id])
        self._actualizar_segun_cocina()
        self.save()

    @transaction.atomic
    def agregar_producto(self, producto, cantidad, nota='', usuario=None):
        self.verificar_abierto()
        producto.descontar_stock(cantidad, pedido=self, usuario=usuario)

        promocion = Promocion.vigente_para(producto)
        detalle = self.detallepedido_set.filter(
            producto=producto, promocion=promocion, precio_unitario=producto.precio,
        ).first() or DetallePedido(
            pedido=self, producto=producto, cantidad=0, precio_unitario=producto.precio, costo_unitario=producto.costo,
            promocion=promocion,
        )
        detalle.cantidad += cantidad
        detalle.sumar_nota(cantidad, nota)
        detalle.calcular_subtotal()
        detalle.save()
        self.recalcular_total()

    @transaction.atomic
    def actualizar_observaciones(self, texto):
        self.verificar_abierto()
        self.observaciones = texto.strip()
        self.save()

    @transaction.atomic
    def cambiar_estado(self, estado_nuevo, estado_en_pantalla=None):
        self.verificar_abierto()
        if estado_en_pantalla and estado_en_pantalla != self.estado:
            raise EstadoModificado(self)
        if estado_nuevo not in ESTADOS_ABIERTOS:
            raise EstadoInvalido(estado_nuevo)
        if estado_nuevo == EstadoPedido.LISTO:
            self.detallepedido_set.update(cantidad_lista=F('cantidad'))
        elif self.estado == EstadoPedido.LISTO:
            self.detallepedido_set.update(cantidad_lista=0)
        self.estado = estado_nuevo
        self._actualizar_segun_cocina()
        self.save()

    def _finalizar(self, estado_final, usuario):
        self.estado = estado_final
        self.cerrado_por = usuario
        self.fecha_cierre = timezone.now()
        self.save()
        if self.mesa:
            self.mesa.liberar()

    @transaction.atomic
    def entregar(self, usuario=None):
        self.verificar_abierto()
        self._finalizar(EstadoPedido.ENTREGADO, usuario)
        if self.cliente:
            self.cliente.sumar_puntos_por_pedido()

    @property
    def total_descuentos(self):
        return self.detallepedido_set.aggregate(suma=Sum('descuento'))['suma'] or 0

    @property
    def pagos(self):
        return self.movimientoscaja_set.filter(tipo=TipoMovimientoCaja.VENTA).order_by('fecha_movimiento', 'id')

    @property
    def pagado(self):
        return self.pagos.aggregate(suma=Sum('monto'))['suma'] or Decimal(0)

    def pagado_por_medio(self):
        return list(
            self.pagos.order_by('medio_de_pago').values_list('medio_de_pago').annotate(suma=Sum('monto')).filter(suma__gt=0)
        )

    def resumen_de_pagos(self):
        return [(MedioDePago(medio_de_pago).label, monto) for medio_de_pago, monto in self.pagado_por_medio()]

    @property
    def falta_pagar(self):
        return (self.total or 0) - self.pagado

    def monto_por_persona(self, personas):
        parte = (self.falta_pagar / personas).to_integral_value(ROUND_CEILING)
        return min(parte, self.falta_pagar)

    @property
    def unidades_sin_comandar(self):
        return self.detallepedido_set.filter(cantidad__gt=F('cantidad_comandada')).aggregate(
            unidades=Sum(F('cantidad') - F('cantidad_comandada'))
        )['unidades'] or 0

    @property
    def detalles_sin_comandar(self):
        return self.detallepedido_set.filter(
            Q(cantidad__gt=F('cantidad_comandada')) | ~Q(nota=F('nota_comandada'))
        ).select_related('producto')

    @transaction.atomic
    def enviar_comanda(self):
        self.verificar_abierto()
        lineas_nuevas = [detalle.linea_nueva_de_comanda() for detalle in self.detalles_sin_comandar]
        if not lineas_nuevas:
            raise NadaParaComandar(self)
        self.detallepedido_set.update(cantidad_comandada=F('cantidad'), nota_comandada=F('nota'))
        return lineas_nuevas

    def comanda_completa(self):
        return [
            {'producto': detalle.producto, 'cantidad': detalle.cantidad, 'nota': detalle.nota}
            for detalle in self.detallepedido_set.select_related('producto')
        ]

    def _caja_para_cobrar(self):
        caja = Cajas.caja_abierta()
        self.verificar_abierto()
        if not self.detallepedido_set.exists():
            raise PedidoSinProductos(self)
        return caja

    def verificar_lo_que_falta(self, falta_en_pantalla):
        self.verificar_abierto()
        if falta_en_pantalla != self.falta_pagar:
            raise CuentaModificada()

    @transaction.atomic
    def cobrar(self, medio_de_pago, usuario=None):
        caja = self._caja_para_cobrar()
        if self.falta_pagar or not self.pagos.exists():
            caja.cobrar_pedido(self, self.falta_pagar, medio_de_pago, usuario)
        self.entregar(usuario)

    @transaction.atomic
    def cobrar_monto(self, monto, medio_de_pago, usuario=None):
        caja = self._caja_para_cobrar()
        if not 0 < monto <= self.falta_pagar:
            raise MontoInvalido()
        pago = caja.cobrar_pedido(self, monto, medio_de_pago, usuario)
        if not self.falta_pagar:
            self.entregar(usuario)
        return pago

    @transaction.atomic
    def cobrar_parte_igual(self, personas, medio_de_pago, usuario=None):
        self.verificar_abierto()
        self.cobrar_monto(self.monto_por_persona(personas), medio_de_pago, usuario)

    @transaction.atomic
    def cobrar_consumo(self, unidades_por_detalle, medio_de_pago, usuario=None):
        self.verificar_abierto()
        monto = sum(
            self.detallepedido_set.get(id=detalle_id).pagar_unidades(unidades)
            for detalle_id, unidades in unidades_por_detalle.items()
        )
        quedan_productos = self.detallepedido_set.filter(cantidad__gt=F('cantidad_pagada')).exists()
        if not quedan_productos and abs(self.falta_pagar - monto) < 1:
            monto = self.falta_pagar
        pago = self.cobrar_monto(min(monto, self.falta_pagar), medio_de_pago, usuario)
        pago.unidades_pagadas = unidades_por_detalle
        pago.save()

    @transaction.atomic
    def devolver_un_pago(self, pago, usuario=None):
        caja = self._caja_para_cobrar()
        pago.refresh_from_db()
        if pago.pedido_id != self.id or not pago.se_puede_devolver:
            raise PagoNoDevolvible()
        caja.devolver_pago(self, pago.monto, pago.medio_de_pago, usuario)
        for detalle_id, unidades in pago.unidades_pagadas.items():
            self.detallepedido_set.filter(id=detalle_id).update(cantidad_pagada=F('cantidad_pagada') - unidades)
        pago.devuelto = True
        pago.save()

    @transaction.atomic
    def devolver_pagos(self, usuario=None):
        caja = self._caja_para_cobrar()
        for medio_de_pago, monto in self.pagado_por_medio():
            caja.devolver_pago(self, monto, medio_de_pago, usuario)
        self.pagos.filter(monto__gt=0).update(devuelto=True)
        self.detallepedido_set.update(cantidad_pagada=0)

    @transaction.atomic
    def cambiar_de_mesa(self, mesa_nueva):
        self.verificar_abierto()
        mesa_nueva.ocupar_si_esta_libre()
        if self.mesa:
            self.mesa.liberar()
        self.mesa = mesa_nueva
        self.tipo = TipoPedido.MESA
        self.save()

    @transaction.atomic
    def juntar_con(self, pedido_destino, usuario=None):
        if self == pedido_destino:
            raise MismoPedido(self)
        self.verificar_abierto()
        pedido_destino.verificar_abierto()

        self.detallepedido_set.update(pedido=pedido_destino)
        self.movimientoscaja_set.update(pedido=pedido_destino)
        self.movimientosinventario_set.update(pedido=pedido_destino)

        pedido_destino.estado = min(self.estado, pedido_destino.estado, key=ORDEN_DE_PREPARACION.index)
        pedido_destino.cliente = pedido_destino.cliente or self.cliente
        observaciones = [pedido_destino.observaciones, self.observaciones]
        pedido_destino.observaciones = '\n'.join(texto for texto in observaciones if texto)
        pedido_destino.recalcular_total()

        self.total = 0
        self.observaciones = f'Se juntó con el pedido #{pedido_destino.id}.'
        self._finalizar(EstadoPedido.CANCELADO, usuario)
        if pedido_destino.mesa:
            pedido_destino.mesa.ocupar()

    @transaction.atomic
    def cancelar(self, usuario=None):
        self.verificar_abierto()
        if self.pagado:
            raise PedidoConPagos(self)
        for detalle in self.detallepedido_set.filter(producto__isnull=False).select_related('producto'):
            detalle.producto.devolver_stock(detalle.cantidad, pedido=self, usuario=usuario)
        self._finalizar(EstadoPedido.CANCELADO, usuario)


class NivelDeStock(models.IntegerChoices):
    AGOTADO = 0, 'Agotado'
    CRITICO = 1, 'Crítico'
    BAJO = 2, 'Bajo'
    NORMAL = 3, 'Normal'


COLOR_SEGUN_NIVEL = {
    NivelDeStock.AGOTADO: 'danger',
    NivelDeStock.CRITICO: 'warning',
    NivelDeStock.BAJO: 'info',
    NivelDeStock.NORMAL: 'success',
}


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

    @classmethod
    def con_stock_bajo(cls):
        return cls.objects.filter(activo=True, stock__lte=F('stock_minimo')).order_by(
            (F('stock_minimo') - F('stock')).desc(), 'nombre',
        )

    @property
    def nivel(self):
        stock, stock_minimo = self.stock or 0, self.stock_minimo or 0
        if stock <= 0:
            return NivelDeStock.AGOTADO
        if stock > stock_minimo:
            return NivelDeStock.NORMAL
        return {True: NivelDeStock.CRITICO, False: NivelDeStock.BAJO}[stock <= stock_minimo / 2]

    @property
    def nivel_label(self):
        return self.nivel.label

    @property
    def nivel_color(self):
        return COLOR_SEGUN_NIVEL[self.nivel]

    @property
    def diferencia(self):
        return (self.stock_minimo or 0) - (self.stock or 0)

    @property
    def margen(self):
        return self.precio - self.costo

    @transaction.atomic
    def _mover_stock(self, cantidad, tipo, pedido=None, motivo='', usuario=None):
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
            usuario=usuario,
        )

    def _verificar_disponible(self, cantidad):
        self.refresh_from_db(fields=['stock'])
        disponible = self.stock or 0
        if cantidad > disponible:
            raise StockInsuficiente(self, disponible)

    @transaction.atomic
    def descontar_stock(self, cantidad, pedido=None, usuario=None):
        self._verificar_disponible(cantidad)
        self._mover_stock(-cantidad, TipoMovimiento.VENTA, pedido=pedido, usuario=usuario)

    def devolver_stock(self, cantidad, pedido=None, usuario=None):
        self._mover_stock(cantidad, TipoMovimiento.DEVOLUCION, pedido=pedido, usuario=usuario)

    def reponer(self, cantidad, motivo='', usuario=None):
        self._mover_stock(cantidad, TipoMovimiento.REPOSICION, motivo=motivo, usuario=usuario)

    @transaction.atomic
    def registrar_perdida(self, cantidad, motivo, usuario=None):
        self._verificar_disponible(cantidad)
        self._mover_stock(-cantidad, TipoMovimiento.PERDIDA, motivo=motivo, usuario=usuario)

    @transaction.atomic
    def ajustar_a_conteo(self, stock_contado, motivo, usuario=None):
        self.refresh_from_db(fields=['stock'])
        self._mover_stock(stock_contado - (self.stock or 0), TipoMovimiento.AJUSTE, motivo=motivo, usuario=usuario)

    def precio_con_aumento(self, porcentaje, redondeo):
        precio_nuevo = self.precio * (100 + porcentaje) / 100
        return (precio_nuevo / redondeo).to_integral_value(ROUND_CEILING) * redondeo

    def alternar_activo(self):
        self.activo = not self.activo
        self.save(update_fields=['activo'])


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
    def vigentes(cls, momento=None):
        promociones_activas = cls.objects.filter(activa=True).prefetch_related('categorias', 'productos')
        return [promocion for promocion in promociones_activas if promocion.esta_vigente(momento)]

    def incluye(self, producto):
        return producto in self.productos.all() or producto.categoria in self.categorias.all()

    @classmethod
    def vigente_para(cls, producto, momento=None):
        return next((promocion for promocion in cls.vigentes(momento) if promocion.incluye(producto)), None)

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
        self.save(update_fields=['activa'])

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
    cantidad_pagada = models.IntegerField(default=0)
    cantidad_lista = models.IntegerField(default=0)
    nota = models.TextField(blank=True, default='')
    nota_comandada = models.TextField(blank=True, default='')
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

    def sumar_nota(self, cantidad, nota):
        if nota:
            self.nota = '\n'.join(texto for texto in (self.nota, f'{cantidad} {nota}') if texto)

    def linea_nueva_de_comanda(self):
        cambio_la_nota = self.nota != self.nota_comandada
        nota_nueva = self.nota.removeprefix(f'{self.nota_comandada}\n') if cambio_la_nota else ''
        return {
            'producto': self.producto,
            'cantidad': max(self.cantidad - self.cantidad_comandada, 0),
            'nota': nota_nueva,
            'nota_anulada': cambio_la_nota and not self.nota,
        }

    @transaction.atomic
    def editar(self, cantidad, nota, usuario=None):
        self.cambiar_cantidad(cantidad, usuario)
        self.nota = nota
        self.save()

    @property
    def cantidad_para_preparar(self):
        return self.cantidad - self.cantidad_lista

    def marcar_lista(self, cantidad_en_pantalla):
        self.cantidad_lista = max(self.cantidad_lista, min(cantidad_en_pantalla, self.cantidad))
        self.save()

    @property
    def cantidad_sin_pagar(self):
        return self.cantidad - self.cantidad_pagada

    @property
    def se_puede_restar(self):
        return self.cantidad > max(self.cantidad_pagada, 1)

    def importe_de(self, unidades):
        return (self.subtotal * unidades / self.cantidad).quantize(Decimal('0.01'), ROUND_HALF_UP)

    @transaction.atomic
    def pagar_unidades(self, unidades):
        self.refresh_from_db()
        if unidades > self.cantidad_sin_pagar:
            raise CuentaModificada()
        importe_ya_pagado = self.importe_de(self.cantidad_pagada)
        self.cantidad_pagada += unidades
        self.save()
        return self.importe_de(self.cantidad_pagada) - importe_ya_pagado

    @transaction.atomic
    def restar_una(self, usuario=None):
        self.refresh_from_db()
        self.cambiar_cantidad(max(self.cantidad - 1, 1), usuario)

    @transaction.atomic
    def cambiar_cantidad(self, cantidad_nueva, usuario=None):
        self.refresh_from_db()
        self.pedido.verificar_abierto()
        if cantidad_nueva < self.cantidad_pagada:
            raise UnidadesYaPagadas(self)
        diferencia = cantidad_nueva - self.cantidad

        mover_stock = {True: self.producto.descontar_stock, False: self.producto.devolver_stock}[diferencia > 0]
        mover_stock(abs(diferencia), pedido=self.pedido, usuario=usuario)

        self.cantidad = cantidad_nueva
        self.cantidad_comandada = min(self.cantidad_comandada, cantidad_nueva)
        self.cantidad_lista = min(self.cantidad_lista, cantidad_nueva)
        self.calcular_subtotal()
        self.save()
        self.pedido.recalcular_total()

    @transaction.atomic
    def quitar(self, usuario=None):
        self.refresh_from_db()
        self.pedido.verificar_abierto()
        if self.cantidad_pagada:
            raise UnidadesYaPagadas(self)
        if self.producto:
            self.producto.devolver_stock(self.cantidad, pedido=self.pedido, usuario=usuario)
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
    unidades_pagadas = models.JSONField(default=dict, blank=True)
    devuelto = models.BooleanField(default=False)
    fecha_movimiento = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True)

    class Meta:
        ordering = ['-fecha_movimiento', '-id']

    def __str__(self):
        return f'{self.get_tipo_display()} ${self.monto} ({self.get_medio_de_pago_display()})'

    @property
    def se_puede_devolver(self):
        return self.tipo == TipoMovimientoCaja.VENTA and self.monto > 0 and not self.devuelto

    @property
    def monto_absoluto(self):
        return abs(self.monto)


class MovimientosInventario(models.Model):
    producto = models.ForeignKey(Productos, models.PROTECT)
    tipo = models.CharField(max_length=20, choices=TipoMovimiento.choices)
    cantidad = models.IntegerField()
    stock_resultante = models.IntegerField(blank=True, null=True)
    pedido = models.ForeignKey(Pedidos, models.SET_NULL, blank=True, null=True)
    motivo = models.CharField(max_length=200, blank=True, null=True)
    costo_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    fecha = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, blank=True, null=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def __str__(self):
        return f'{self.get_tipo_display()} {self.cantidad:+d} {self.producto}'

    @property
    def costo_total(self):
        return abs(self.cantidad) * self.costo_unitario