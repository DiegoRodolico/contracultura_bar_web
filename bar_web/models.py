from datetime import timedelta

from django.db import models, transaction
from django.db.models import Sum
from django.utils import timezone


# ---------- Errores de negocio ----------
# Los métodos de los modelos lanzan estos errores cuando algo no se puede hacer.
# Las vistas los atrapan con try/except y le muestran el mensaje al usuario.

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


class Cajas(models.Model):
    fecha_apertura = models.DateTimeField(blank=True, null=True)
    fecha_cierre = models.DateTimeField(blank=True, null=True)
    monto_inicial = models.DecimalField(max_digits=10, decimal_places=2)
    monto_final = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    estado = models.CharField(max_length=7, blank=True, null=True)
    observaciones = models.TextField(blank=True, null=True)
    usuario = models.ForeignKey('Clientes', models.DO_NOTHING, blank=True, null=True)

    def __str__(self):
        return f"Caja #{self.id}"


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
    nombre = models.CharField(max_length=100)
    telefono = models.CharField(max_length=20, blank=True, null=True)
    puntos = models.IntegerField(blank=True, null=True, default=0)
    fecha_registro = models.DateTimeField(auto_now_add=True, blank=True, null=True)

    def __str__(self):
        return self.nombre


class EstadoPedido(models.TextChoices):
    PENDIENTE = 'PENDIENTE'
    PREPARANDO = 'PREPARANDO'
    LISTO = 'LISTO'
    CANCELADO = 'CANCELADO'
    ENTREGADO = 'ENTREGADO'


# frozenset: conjunto fijo, preguntar "¿está adentro?" es instantáneo
ESTADOS_ABIERTOS = frozenset({EstadoPedido.PENDIENTE, EstadoPedido.PREPARANDO, EstadoPedido.LISTO})
ESTADOS_CERRADOS = frozenset({EstadoPedido.ENTREGADO, EstadoPedido.CANCELADO})

# Orden de la cocina: Pendiente -> Preparando -> Listo (después de Listo, se entrega)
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
    # La mesa se marca "Reservada" una hora antes, no desde que se carga la reserva
    ANTICIPACION = timedelta(hours=1)
    # Si no llegan en este tiempo, la reserva vence sola y la mesa se libera
    TOLERANCIA = timedelta(minutes=30)
    # Tiempo que se calcula que ocupa una reserva (para no superponer dos en la misma mesa)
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
        return f'Reserva de {self.nombre} - Mesa {self.mesa.numero} - {self.fecha_hora:%d/%m %H:%M}'

    @property
    def activa(self):
        return self.estado == EstadoReserva.ACTIVA

    @property
    def texto_para_pedido(self):
        # "Reserva de Pérez (4 personas) - cumpleaños": se copia a las observaciones del pedido
        partes = [f'Reserva de {self.nombre} ({self.personas} personas)', self.observaciones]
        return ' - '.join(parte for parte in partes if parte)

    @classmethod
    def actualizar_estado_mesas(cls):
        # Se llama cada vez que se muestran las mesas, así siempre están al día.
        ahora = timezone.now()

        # 1) Las reservas activas que pasaron la tolerancia vencen ("No vino")
        cls.objects.filter(estado=EstadoReserva.ACTIVA, fecha_hora__lt=ahora - cls.TOLERANCIA).update(
            estado=EstadoReserva.VENCIDA
        )

        # 2) Mesas que tienen una reserva activa dentro de la próxima hora
        mesas_con_reserva_cerca = cls.objects.filter(
            estado=EstadoReserva.ACTIVA, fecha_hora__lte=ahora + cls.ANTICIPACION,
        ).values('mesa_id')

        # 3) Las libres con reserva cerca pasan a Reservada; las Reservadas sin reserva cerca se liberan.
        #    Las ocupadas no se tocan.
        Mesas.objects.filter(estado=EstadoMesa.LIBRE, id__in=mesas_con_reserva_cerca).update(estado=EstadoMesa.RESERVADA)
        Mesas.objects.filter(estado=EstadoMesa.RESERVADA).exclude(id__in=mesas_con_reserva_cerca).update(estado=EstadoMesa.LIBRE)

    def _cerrar(self, estado_final):
        if not self.activa:
            raise ReservaNoActiva(self)
        self.estado = estado_final
        self.save()
        Reservas.actualizar_estado_mesas()

    def cumplir(self):
        # Llegaron: la mesa queda libre para abrirles el pedido
        self._cerrar(EstadoReserva.CUMPLIDA)

    def cancelar(self):
        self._cerrar(EstadoReserva.CANCELADA)


class Pedidos(models.Model):
    mesa = models.ForeignKey(Mesas, models.DO_NOTHING, blank=True, null=True)
    cliente = models.ForeignKey(Clientes, models.DO_NOTHING, blank=True, null=True)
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
        # Solo los pedidos abiertos se pueden modificar
        if not self.abierto:
            raise PedidoCerrado(self)

    def recalcular_total(self):
        # La suma la hace la base de datos, sin traer las líneas a Python
        self.total = self.detallepedido_set.aggregate(suma=Sum('subtotal'))['suma'] or 0
        self.save()

    @transaction.atomic
    def agregar_producto(self, producto, cantidad):
        # @transaction.atomic: si algo falla a mitad de camino no se guarda nada,
        # así el stock y el pedido nunca quedan descuadrados.
        self.verificar_abierto()
        producto.descontar_stock(cantidad, pedido=self)

        # Si el producto ya está en el pedido se suma a esa línea; si no, se crea una nueva
        detalle = self.detallepedido_set.filter(producto=producto).first() or DetallePedido(
            pedido=self, producto=producto, cantidad=0, precio_unitario=producto.precio,
        )
        detalle.cantidad += cantidad
        detalle.calcular_subtotal()
        detalle.save()
        self.recalcular_total()

    def actualizar_observaciones(self, texto):
        self.verificar_abierto()
        self.observaciones = texto.strip()
        self.save()

    def cambiar_estado(self, estado_nuevo):
        # Solo para moverse entre Pendiente, Preparando y Listo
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

    def entregar(self):
        self.verificar_abierto()
        self._finalizar(EstadoPedido.ENTREGADO)

    @transaction.atomic
    def cancelar(self):
        # Al cancelar se devuelve todo el stock. Como verificar_abierto() corta si ya
        # estaba cancelado o entregado, el stock nunca se devuelve dos veces.
        self.verificar_abierto()
        for detalle in self.detallepedido_set.filter(producto__isnull=False).select_related('producto'):
            detalle.producto.devolver_stock(detalle.cantidad, pedido=self)
        self._finalizar(EstadoPedido.CANCELADO)


class Productos(models.Model):
    nombre = models.CharField(max_length=100)
    categoria = models.ForeignKey(Categorias, models.CASCADE, blank=True, null=True)
    precio = models.DecimalField(max_digits=10, decimal_places=2)
    costo = models.DecimalField(max_digits=10, decimal_places=2)
    stock = models.IntegerField(blank=True, null=True, default=0)
    stock_minimo = models.IntegerField(blank=True, null=True, default=5)
    descripcion = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True, blank=True, null=True)

    def __str__(self):
        return self.nombre

    # ---------- Movimientos de stock ----------
    # Todo cambio de stock pasa por _mover_stock(): cambia el número y deja
    # registrado el movimiento en el historial (MovimientosInventario).

    def _mover_stock(self, cantidad, tipo, pedido=None, motivo=''):
        # cantidad positiva = entra mercadería, negativa = sale
        if cantidad == 0:
            return  # no hubo cambio, no hay nada que registrar
        self.stock = (self.stock or 0) + cantidad
        self.save()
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
        disponible = self.stock or 0
        if cantidad > disponible:
            raise StockInsuficiente(self, disponible)

    def descontar_stock(self, cantidad, pedido=None):
        self._verificar_disponible(cantidad)
        self._mover_stock(-cantidad, TipoMovimiento.VENTA, pedido=pedido)

    def devolver_stock(self, cantidad, pedido=None):
        self._mover_stock(cantidad, TipoMovimiento.DEVOLUCION, pedido=pedido)

    def reponer(self, cantidad, motivo=''):
        self._mover_stock(cantidad, TipoMovimiento.REPOSICION, motivo=motivo)

    def registrar_perdida(self, cantidad, motivo):
        # Roturas, vencimientos, consumo del personal, etc.
        self._verificar_disponible(cantidad)
        self._mover_stock(-cantidad, TipoMovimiento.PERDIDA, motivo=motivo)

    def ajustar_a_conteo(self, stock_contado, motivo):
        # Después de contar la mercadería: deja el stock en lo que realmente hay
        self._mover_stock(stock_contado - (self.stock or 0), TipoMovimiento.AJUSTE, motivo=motivo)

    def alternar_activo(self):
        # Los productos no se borran (están en pedidos viejos): se activan o desactivan
        self.activo = not self.activo
        self.save()


class DetallePedido(models.Model):
    pedido = models.ForeignKey(Pedidos, models.CASCADE, blank=True, null=True)
    producto = models.ForeignKey(Productos, models.DO_NOTHING, blank=True, null=True)
    cantidad = models.IntegerField()
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    estado = models.CharField(max_length=20, choices=EstadoPedido.choices, default=EstadoPedido.PENDIENTE)

    def calcular_subtotal(self):
        self.subtotal = self.precio_unitario * self.cantidad

    @transaction.atomic
    def cambiar_cantidad(self, cantidad_nueva):
        self.pedido.verificar_abierto()
        diferencia = cantidad_nueva - self.cantidad

        # Si sube la cantidad se descuenta stock; si baja, se devuelve
        mover_stock = {True: self.producto.descontar_stock, False: self.producto.devolver_stock}[diferencia > 0]
        mover_stock(abs(diferencia), pedido=self.pedido)

        self.cantidad = cantidad_nueva
        self.calcular_subtotal()
        self.save()
        self.pedido.recalcular_total()

    @transaction.atomic
    def quitar(self):
        self.pedido.verificar_abierto()
        if self.producto:
            self.producto.devolver_stock(self.cantidad, pedido=self.pedido)
        self.delete()
        self.pedido.recalcular_total()


class MovimientosCaja(models.Model):
    caja = models.ForeignKey(Cajas, models.DO_NOTHING)
    tipo = models.CharField(max_length=8)
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    descripcion = models.CharField(max_length=200)
    pedido = models.ForeignKey(Pedidos, models.DO_NOTHING, blank=True, null=True)
    referencia = models.CharField(max_length=50, blank=True, null=True)
    fecha_movimiento = models.DateTimeField(auto_now_add=True, blank=True, null=True)


class MovimientosInventario(models.Model):
    producto = models.ForeignKey(Productos, models.DO_NOTHING)
    tipo = models.CharField(max_length=20, choices=TipoMovimiento.choices)
    cantidad = models.IntegerField()  # positiva = entra, negativa = sale
    stock_resultante = models.IntegerField(blank=True, null=True)  # cómo quedó el stock después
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
        # Valor del movimiento en plata (útil para saber cuánto se perdió o se repuso)
        return abs(self.cantidad) * self.costo_unitario