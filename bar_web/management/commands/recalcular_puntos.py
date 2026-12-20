from django.core.management.base import BaseCommand

from bar_web.models import Clientes


class Command(BaseCommand):
    help = 'Recalcula los puntos de todos los clientes contando sus pedidos entregados'

    def handle(self, *args, **options):
        for cliente in Clientes.objects.order_by('nombre'):
            puntos_anteriores = cliente.puntos or 0
            cliente.recalcular_puntos()
            self.stdout.write(f'  {cliente.nombre}: {puntos_anteriores} -> {cliente.puntos}')

        self.stdout.write(self.style.SUCCESS(
            f'\nListo. Regla actual: {Clientes.PUNTOS_POR_PEDIDO} punto(s) por pedido entregado.'
        ))
