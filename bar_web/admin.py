from django.contrib import admin
from .models import Categorias, Clientes, DetallePedido, Mesas, MovimientosInventario, Pedidos, Productos, Reservas

admin.site.register(Clientes)
admin.site.register(Categorias)
admin.site.register(Productos)
admin.site.register(DetallePedido)
admin.site.register(Mesas)
admin.site.register(Pedidos)
admin.site.register(MovimientosInventario)
admin.site.register(Reservas)
