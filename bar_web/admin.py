from django.contrib import admin
from .models import Cajas, Categorias, Configuracion, Clientes, DetallePedido, Mesas, MovimientosCaja, MovimientosInventario, Pedidos, Perfil, Productos, Promocion, Reservas

admin.site.register(Clientes)
admin.site.register(Categorias)
admin.site.register(Productos)
admin.site.register(DetallePedido)
admin.site.register(Mesas)
admin.site.register(Pedidos)
admin.site.register(MovimientosInventario)
admin.site.register(Reservas)
admin.site.register(Cajas)
admin.site.register(MovimientosCaja)
admin.site.register(Configuracion)
admin.site.register(Promocion)
admin.site.register(Perfil)
