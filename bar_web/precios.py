from django.db import transaction

from .models import PreciosModificados, Productos


class AumentoDePrecios:
    def __init__(self, categoria, porcentaje, redondeo):
        self.categoria = categoria
        self.porcentaje = porcentaje
        self.redondeo = redondeo

    @property
    def productos(self):
        productos_activos = Productos.objects.filter(activo=True).select_related('categoria')
        if self.categoria:
            productos_activos = productos_activos.filter(categoria=self.categoria)
        return productos_activos.order_by('categoria__nombre', 'nombre')

    def vista_previa(self):
        return [
            {
                'producto': producto,
                'precio_nuevo': producto.precio_con_aumento(self.porcentaje, self.redondeo),
            }
            for producto in self.productos
        ]

    def huella_de_precios(self):
        return '-'.join(f'{producto.id}:{producto.precio}' for producto in self.productos)

    @transaction.atomic
    def aplicar(self, huella_en_pantalla):
        if huella_en_pantalla != self.huella_de_precios():
            raise PreciosModificados()
        filas = self.vista_previa()
        for fila in filas:
            fila['producto'].precio = fila['precio_nuevo']
            fila['producto'].save(update_fields=['precio'])
        return len(filas)
