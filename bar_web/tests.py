from datetime import datetime
from zoneinfo import ZoneInfo

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse

from .analytics import obtener_dataframe_ventas
from .models import Categorias, Clientes, DetallePedido, Mesas, Pedidos, Productos
from .views import productos_con_stock_bajo


class BaseBarTest(TestCase):
    def setUp(self):
        self.cat = Categorias.objects.create(nombre='Cervezas')
        self.ipa = Productos.objects.create(
            nombre='IPA', categoria=self.cat, precio=1000, costo=400, stock=10, stock_minimo=5,
        )
        self.mesa = Mesas.objects.create(numero=1, estado='OCUPADA')
        self.pedido = Pedidos.objects.create(mesa=self.mesa, tipo='MESA', estado='PENDIENTE')

    def agregar(self, cantidad, producto=None):
        producto = producto or self.ipa
        return self.client.post(
            reverse('ticket_pedido', args=[self.pedido.id]),
            {'producto': producto.id, 'cantidad': cantidad},
        )

    def stock(self, producto=None):
        return Productos.objects.get(id=(producto or self.ipa).id).stock


class CancelarPedidoTests(BaseBarTest):
    def test_cancelar_repone_stock_una_sola_vez(self):
        self.agregar(4)
        self.assertEqual(self.stock(), 6)

        url = reverse('cancelar_pedido', args=[self.pedido.id])
        self.client.post(url)
        self.assertEqual(self.stock(), 10)

        self.client.post(url)  # segundo intento: no debe volver a sumar
        self.assertEqual(self.stock(), 10)

    def test_no_se_puede_cancelar_un_pedido_entregado(self):
        self.agregar(3)
        self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]))
        self.client.post(reverse('cancelar_pedido', args=[self.pedido.id]))

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'ENTREGADO')
        self.assertEqual(self.stock(), 7)

    def test_cancelar_libera_la_mesa(self):
        self.client.post(reverse('cancelar_pedido', args=[self.pedido.id]))
        self.mesa.refresh_from_db()
        self.assertEqual(self.mesa.estado, 'LIBRE')


class AccionesSoloPorPostTests(BaseBarTest):
    def test_get_no_modifica_nada(self):
        self.agregar(2)
        detalle = DetallePedido.objects.get()
        cliente = Clientes.objects.create(nombre='Ana')

        urls = [
            reverse('cancelar_pedido', args=[self.pedido.id]),
            reverse('cerrar_pedido', args=[self.pedido.id]),
            reverse('eliminar_detalle', args=[detalle.id]),
            reverse('eliminar_cliente', args=[cliente.id]),
        ]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 405, url)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'PENDIENTE')
        self.assertTrue(DetallePedido.objects.filter(id=detalle.id).exists())
        self.assertTrue(Clientes.objects.filter(id=cliente.id).exists())


class EliminarClienteTests(TestCase):
    def test_cliente_con_pedidos_no_se_borra_ni_da_error(self):
        cliente = Clientes.objects.create(nombre='Ana')
        Pedidos.objects.create(cliente=cliente, tipo='BARRA')

        resp = self.client.post(reverse('eliminar_cliente', args=[cliente.id]))

        self.assertRedirects(resp, reverse('cliente'))
        self.assertTrue(Clientes.objects.filter(id=cliente.id).exists())
        textos = [str(m) for m in get_messages(resp.wsgi_request)]
        self.assertTrue(any('No se puede eliminar' in t for t in textos))

    def test_cliente_sin_pedidos_se_borra(self):
        cliente = Clientes.objects.create(nombre='Beto')
        self.client.post(reverse('eliminar_cliente', args=[cliente.id]))
        self.assertFalse(Clientes.objects.filter(id=cliente.id).exists())


class EditarDetalleTests(BaseBarTest):
    def test_no_permite_superar_el_stock(self):
        self.agregar(4)  # stock 10 -> 6
        detalle = DetallePedido.objects.get()

        resp = self.client.post(reverse('editar_detalle', args=[detalle.id]), {'cantidad': 11})

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Stock insuficiente')
        self.assertEqual(self.stock(), 6)
        detalle.refresh_from_db()
        self.assertEqual(detalle.cantidad, 4)

    def test_puede_usar_justo_todo_el_stock(self):
        self.agregar(4)
        detalle = DetallePedido.objects.get()
        self.client.post(reverse('editar_detalle', args=[detalle.id]), {'cantidad': 10})
        self.assertEqual(self.stock(), 0)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, 10000)

    def test_bajar_cantidad_devuelve_stock(self):
        self.agregar(4)
        detalle = DetallePedido.objects.get()
        self.client.post(reverse('editar_detalle', args=[detalle.id]), {'cantidad': 1})
        self.assertEqual(self.stock(), 9)


class PedidoCerradoTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.agregar(2)
        self.detalle = DetallePedido.objects.get()
        self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]))

    def test_no_se_agregan_productos(self):
        self.agregar(1)
        self.assertEqual(DetallePedido.objects.count(), 1)
        self.assertEqual(self.stock(), 8)

    def test_no_se_editan_ni_borran_renglones(self):
        self.client.post(reverse('editar_detalle', args=[self.detalle.id]), {'cantidad': 5})
        self.client.post(reverse('eliminar_detalle', args=[self.detalle.id]))
        self.detalle.refresh_from_db()
        self.assertEqual(self.detalle.cantidad, 2)
        self.assertEqual(self.stock(), 8)

    def test_ticket_cerrado_no_muestra_formulario(self):
        resp = self.client.get(reverse('ticket_pedido', args=[self.pedido.id]))
        self.assertNotContains(resp, 'Agregar al pedido')


class AgregarProductoTests(BaseBarTest):
    def test_stock_insuficiente(self):
        resp = self.agregar(11)
        self.assertContains(resp, 'Stock insuficiente')
        self.assertEqual(self.stock(), 10)

    def test_producto_con_stock_vacio_no_rompe(self):
        sin_stock = Productos.objects.create(nombre='X', precio=1, costo=1, stock=None)
        resp = self.agregar(1, producto=sin_stock)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Stock insuficiente')

    def test_mismo_producto_se_suma_a_la_linea_existente(self):
        self.agregar(2)
        self.agregar(3)

        self.assertEqual(DetallePedido.objects.filter(pedido=self.pedido).count(), 1)
        detalle = DetallePedido.objects.get()
        self.assertEqual(detalle.cantidad, 5)
        self.assertEqual(detalle.subtotal, 5000)
        self.assertEqual(self.stock(), 5)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, 5000)

    def test_sumar_sin_stock_suficiente_no_toca_la_linea(self):
        self.agregar(8)
        resp = self.agregar(3)  # quedan 2
        self.assertContains(resp, 'Stock insuficiente')
        self.assertEqual(DetallePedido.objects.get().cantidad, 8)
        self.assertEqual(self.stock(), 2)

    def test_productos_distintos_van_en_lineas_separadas(self):
        lager = Productos.objects.create(nombre='Lager', precio=800, costo=300, stock=10)
        self.agregar(1)
        self.agregar(1, producto=lager)
        self.assertEqual(DetallePedido.objects.filter(pedido=self.pedido).count(), 2)

    def test_productos_inactivos_no_se_ofrecen(self):
        Productos.objects.create(nombre='Discontinuada', precio=1, costo=1, stock=5, activo=False)
        resp = self.client.get(reverse('ticket_pedido', args=[self.pedido.id]))
        self.assertNotContains(resp, 'Discontinuada')


class StockCriticoTests(TestCase):
    def test_los_mas_criticos_primero(self):
        Productos.objects.create(nombre='Poco', precio=1, costo=1, stock=9, stock_minimo=10)
        Productos.objects.create(nombre='Mucho', precio=1, costo=1, stock=0, stock_minimo=10)
        Productos.objects.create(nombre='Medio', precio=1, costo=1, stock=5, stock_minimo=10)
        nombres = [p.nombre for p in productos_con_stock_bajo()]
        self.assertEqual(nombres, ['Mucho', 'Medio', 'Poco'])


class ReponerStockTests(BaseBarTest):
    def test_next_externo_se_ignora(self):
        resp = self.client.post(
            reverse('reponer_stock', args=[self.ipa.id]),
            {'cantidad': 1, 'next': 'https://sitio-malicioso.example/'},
        )
        self.assertRedirects(resp, reverse('stock_critico'))

    def test_next_interno_se_respeta(self):
        resp = self.client.post(
            reverse('reponer_stock', args=[self.ipa.id]),
            {'cantidad': 1, 'next': '/reponer?modo=todos'},
        )
        self.assertEqual(resp.url, '/reponer?modo=todos')


class AnalyticsTests(TestCase):
    def test_dias_invalido_no_da_500(self):
        for valor in ['abc', '', '-5', '99999']:
            resp = self.client.get(reverse('analytics'), {'dias': valor})
            self.assertEqual(resp.status_code, 200, valor)

    def test_horas_en_hora_argentina(self):
        prod = Productos.objects.create(nombre='IPA', precio=100, costo=1, stock=10)
        pedido = Pedidos.objects.create(tipo='BARRA', estado='ENTREGADO')
        # 22:30 en Buenos Aires = 01:30 UTC del día siguiente
        hora_local = datetime(2026, 12, 18, 22, 30, tzinfo=ZoneInfo('America/Argentina/Buenos_Aires'))
        Pedidos.objects.filter(id=pedido.id).update(fecha_creacion=hora_local)
        DetallePedido.objects.create(pedido=pedido, producto=prod, cantidad=1,
                                     precio_unitario=100, subtotal=100)

        df = obtener_dataframe_ventas(dias=3650)
        self.assertEqual(df.iloc[0]['hora'], 22)
        self.assertEqual(str(df.iloc[0]['dia']), '2026-12-18')


class EstadoPedidoTests(BaseBarTest):
    def cambiar(self, estado, **extra):
        return self.client.post(
            reverse('cambiar_estado_pedido', args=[self.pedido.id]), {'estado': estado, **extra}
        )

    def estado(self):
        self.pedido.refresh_from_db()
        return self.pedido.estado

    def test_avanza_pendiente_preparando_listo(self):
        self.assertEqual(self.pedido.siguiente_estado, 'PREPARANDO')
        self.cambiar('PREPARANDO')
        self.assertEqual(self.estado(), 'PREPARANDO')
        self.assertEqual(self.pedido.siguiente_estado, 'LISTO')
        self.cambiar('LISTO')
        self.assertEqual(self.estado(), 'LISTO')
        self.assertIsNone(self.pedido.siguiente_estado)

    def test_se_puede_volver_atras_para_corregir(self):
        self.cambiar('LISTO')
        self.cambiar('PENDIENTE')
        self.assertEqual(self.estado(), 'PENDIENTE')

    def test_no_permite_entregar_ni_cancelar_por_aca(self):
        self.agregar(2)
        for estado in ['ENTREGADO', 'CANCELADO', 'CUALQUIERA']:
            self.cambiar(estado)
            self.assertEqual(self.estado(), 'PENDIENTE', estado)
        self.assertEqual(self.stock(), 8)

    def test_pedido_cerrado_no_cambia(self):
        self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]))
        self.cambiar('PREPARANDO')
        self.assertEqual(self.estado(), 'ENTREGADO')

    def test_solo_post(self):
        resp = self.client.get(reverse('cambiar_estado_pedido', args=[self.pedido.id]))
        self.assertEqual(resp.status_code, 405)

    def test_vuelve_a_la_pagina_de_origen(self):
        resp = self.cambiar('PREPARANDO', next='/pedido?vista=activos')
        self.assertEqual(resp.url, '/pedido?vista=activos')
        resp = self.cambiar('LISTO', next='https://otro-sitio.example/')
        self.assertEqual(resp.url, reverse('ticket_pedido', args=[self.pedido.id]))

    def test_botones_en_pantallas(self):
        lista = self.client.get(reverse('pedido'))
        self.assertContains(lista, 'Preparar')
        ticket = self.client.get(reverse('ticket_pedido', args=[self.pedido.id]))
        self.assertContains(ticket, 'value="LISTO"')

        self.cambiar('LISTO')
        lista = self.client.get(reverse('pedido'))
        self.assertContains(lista, 'Entregar')
