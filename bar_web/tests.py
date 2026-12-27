import re
import sqlite3
from datetime import datetime, time, timedelta
from decimal import Decimal
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.messages import get_messages
from django.contrib.auth.models import User
from django.db.models import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone

import abrir_bar

from .analytics import (
    ganancia_por_producto, obtener_dataframe_ventas, resumen_de_cajas, resumen_general, ventas_por_dia,
    ventas_por_medio_de_pago,
)
from .backups import Backup, CarpetaDeBackups
from .forms import iniciarPedidoForm, productoForm
from .models import (
    Cajas, CajaCerrada, CajaYaAbierta, MovimientosCaja, Categorias, Configuracion, NadaParaComandar, Promocion, Clientes, DetallePedido, Mesas, MovimientosInventario, Pedidos, Productos, Reservas,
    Perfil, Rol, EstadoInvalido, MesaNoDisponible, MismoPedido, MontoInvalido, PagoNoDevolvible, PagosSuperanElTotal, PedidoCerrado, PedidoConPagos, UnidadesYaPagadas, ReservaNoActiva, StockInsuficiente,
)
from .roles import MENU, VISTAS_DEL_CAJERO, VISTAS_SEGUN_ROL
from .urls import urlpatterns


NAVEGADOR_DE_CELULAR = 'Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/159.0 Mobile Safari/537.36'


class TestConUsuario(TestCase):
    def setUp(self):
        self.usuario = User.objects.create(username='mozo')
        Perfil.asignar(self.usuario, Rol.ENCARGADO)
        self.client.force_login(self.usuario)


class BaseBarTest(TestConUsuario):
    def setUp(self):
        super().setUp()
        self.categoria = Categorias.objects.create(nombre='Cervezas')
        self.ipa = Productos.objects.create(
            nombre='IPA', categoria=self.categoria, precio=1000, costo=400, stock=10, stock_minimo=5,
        )
        self.mesa = Mesas.objects.create(numero=1, estado='OCUPADA')
        self.pedido = Pedidos.objects.create(mesa=self.mesa, tipo='MESA', estado='PENDIENTE')
        self.caja = Cajas.abrir(1000, self.usuario)

    def agregar(self, cantidad, producto=None):
        producto = producto or self.ipa
        return self.client.post(
            reverse('ticket_pedido', args=[self.pedido.id]),
            {'producto': producto.id, 'cantidad': cantidad},
        )

    def cobrar(self, medio_de_pago='EFECTIVO'):
        return self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]), {'medio_de_pago': medio_de_pago})

    def stock(self, producto=None):
        return Productos.objects.get(id=(producto or self.ipa).id).stock


class CancelarPedidoTests(BaseBarTest):
    def test_cancelar_repone_stock_una_sola_vez(self):
        self.agregar(4)
        self.assertEqual(self.stock(), 6)

        url = reverse('cancelar_pedido', args=[self.pedido.id])
        self.client.post(url)
        self.assertEqual(self.stock(), 10)

        self.client.post(url)
        self.assertEqual(self.stock(), 10)

    def test_no_se_puede_cancelar_un_pedido_entregado(self):
        self.agregar(3)
        self.cobrar()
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


class EliminarClienteTests(TestConUsuario):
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
        self.agregar(4)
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
        self.cobrar()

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
        resp = self.agregar(3)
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


class StockCriticoTests(TestConUsuario):
    def test_los_mas_criticos_primero(self):
        Productos.objects.create(nombre='Poco', precio=1, costo=1, stock=9, stock_minimo=10)
        Productos.objects.create(nombre='Mucho', precio=1, costo=1, stock=0, stock_minimo=10)
        Productos.objects.create(nombre='Medio', precio=1, costo=1, stock=5, stock_minimo=10)
        nombres = [producto.nombre for producto in Productos.con_stock_bajo()]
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


class AnalyticsTests(TestConUsuario):
    def test_dias_invalido_no_da_500(self):
        for valor in ['abc', '', '-5', '99999']:
            resp = self.client.get(reverse('analytics'), {'dias': valor})
            self.assertEqual(resp.status_code, 200, valor)

    def test_horas_en_hora_argentina(self):
        prod = Productos.objects.create(nombre='IPA', precio=100, costo=1, stock=10)
        pedido = Pedidos.objects.create(tipo='BARRA', estado='ENTREGADO')
        hora_local = datetime(2026, 12, 18, 22, 30, tzinfo=ZoneInfo('America/Argentina/Buenos_Aires'))
        Pedidos.objects.filter(id=pedido.id).update(fecha_creacion=hora_local)
        DetallePedido.objects.create(pedido=pedido, producto=prod, cantidad=1,
                                     precio_unitario=100, subtotal=100)

        df = obtener_dataframe_ventas(dias=3650)
        self.assertEqual(df.iloc[0]['hora'], 22)
        self.assertEqual(str(df.iloc[0]['dia']), '2026-12-18')


class AnalyticsGananciaTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.fernet = Productos.objects.create(nombre='Fernet', precio=3000, costo=2700, stock=10)

    def test_cada_venta_guarda_el_costo_del_momento(self):
        self.agregar(2)
        Productos.objects.filter(id=self.ipa.id).update(costo=900)
        self.agregar(1)
        self.assertEqual(DetallePedido.objects.get().costo_unitario, 400)

    def test_ganancia_y_margen(self):
        self.agregar(2)
        self.agregar(1, self.fernet)
        self.cobrar()

        df = obtener_dataframe_ventas(dias=30)
        resumen = resumen_general(df, 30)
        self.assertEqual(resumen['facturacion_total'], 5000)
        self.assertEqual(resumen['ganancia_total'], 5000 - 800 - 2700)
        self.assertEqual(resumen['margen'], 30.0)

        por_producto = ganancia_por_producto(df)
        self.assertEqual([fila['producto'] for fila in por_producto], ['IPA', 'Fernet'])
        self.assertEqual(por_producto[0]['ganancia'], 1200)
        self.assertEqual(por_producto[0]['margen'], 60.0)
        self.assertEqual(por_producto[1]['margen'], 10.0)

    def test_ventas_por_medio_de_pago(self):
        self.agregar(2)
        self.cobrar('QR')
        otro_pedido = Pedidos.objects.create(tipo='BARRA')
        otro_pedido.agregar_producto(self.fernet, 1)
        otro_pedido.cobrar('EFECTIVO')

        self.assertEqual(ventas_por_medio_de_pago(30), {'labels': ['Efectivo', 'QR / Mercado Pago'], 'valores': [3000.0, 2000.0]})

    def test_resumen_de_cajas_separa_faltantes_y_sobrantes(self):
        self.caja.cerrar(800)
        Cajas.abrir(1000, self.usuario).cerrar(1300)
        Cajas.abrir(1000, self.usuario).cerrar(1000)

        resumen = resumen_de_cajas(30)
        self.assertEqual(resumen['cantidad'], 3)
        self.assertEqual(resumen['faltantes'], -200)
        self.assertEqual(resumen['sobrantes'], 300)

    def test_la_pantalla_muestra_ganancia_y_menor_margen(self):
        self.agregar(1, self.fernet)
        self.cobrar()
        respuesta = self.client.get(reverse('analytics'))
        self.assertContains(respuesta, 'Ganancia')
        self.assertContains(respuesta, 'Los de menor margen')
        self.assertEqual(respuesta.context['menor_margen'][0]['producto'], 'Fernet')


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
        self.agregar(1)
        self.cobrar()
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
        self.assertContains(lista, reverse('ticket_pedido', args=[self.pedido.id]) + '#cobrar')


class ProductoABMTests(TestConUsuario):
    def setUp(self):
        super().setUp()
        self.categoria = Categorias.objects.create(nombre='Tragos', icono='🍸')

    def datos(self, **extra):
        base = {'nombre': 'Negroni', 'categoria': self.categoria.id, 'precio': '3000', 'costo': '1200',
                'stock': '20', 'stock_minimo': '5', 'descripcion': '', 'activo': 'on'}
        base.update(extra)
        return base

    def test_crear_producto(self):
        resp = self.client.post(reverse('producto_nuevo'), self.datos())
        self.assertRedirects(resp, reverse('producto'))
        p = Productos.objects.get(nombre='Negroni')
        self.assertEqual((p.stock, p.stock_minimo, p.categoria), (20, 5, self.categoria))

    def test_nombre_repetido_sin_importar_mayusculas(self):
        Productos.objects.create(nombre='Negroni', precio=1, costo=1)
        resp = self.client.post(reverse('producto_nuevo'), self.datos(nombre='  negroni '))
        self.assertContains(resp, 'Ya existe un producto')
        self.assertEqual(Productos.objects.count(), 1)

    def test_valores_negativos(self):
        resp = self.client.post(reverse('producto_nuevo'), self.datos(precio='-1', stock='-3'))
        self.assertContains(resp, 'No puede ser negativo', count=2)
        self.assertFalse(Productos.objects.exists())

    def test_editar_no_toca_el_stock(self):
        p = Productos.objects.create(nombre='Negroni', precio=1, costo=1, stock=7, stock_minimo=2)
        form = self.client.get(reverse('producto_editar', args=[p.id]))
        self.assertNotContains(form, 'name="stock"')

        self.client.post(reverse('producto_editar', args=[p.id]),
                         self.datos(precio='3500', stock='999'))
        p.refresh_from_db()
        self.assertEqual(p.precio, 3500)
        self.assertEqual(p.stock, 7)

    def test_editar_conserva_su_propio_nombre(self):
        p = Productos.objects.create(nombre='Negroni', precio=1, costo=1, stock=7)
        resp = self.client.post(reverse('producto_editar', args=[p.id]), self.datos(precio='10'))
        self.assertRedirects(resp, reverse('producto'))

    def test_desactivar_y_reactivar(self):
        p = Productos.objects.create(nombre='Negroni', categoria=self.categoria, precio=1, costo=1, stock=3)
        url = reverse('producto_activar', args=[p.id])
        self.assertEqual(self.client.get(url).status_code, 405)

        self.client.post(url)
        p.refresh_from_db()
        self.assertFalse(p.activo)
        tarjeta = reverse('producto_editar', args=[p.id])
        self.assertNotContains(self.client.get(reverse('producto')), tarjeta)
        self.assertContains(self.client.get(reverse('producto') + '?inactivos=1'), tarjeta)

        self.client.post(url)
        p.refresh_from_db()
        self.assertTrue(p.activo)

    def test_categoria_precargada_desde_link(self):
        resp = self.client.get(reverse('producto_nuevo') + f'?categoria={self.categoria.id}')
        self.assertContains(resp, f'<option value="{self.categoria.id}" selected>')


class CategoriaABMTests(TestConUsuario):
    def test_crear_editar_y_listar(self):
        self.client.post(reverse('categoria_nueva'), {'nombre': 'Vinos', 'icono': '🍷', 'descripcion': ''})
        cat = Categorias.objects.get(nombre='Vinos')
        self.client.post(reverse('categoria_editar', args=[cat.id]),
                         {'nombre': 'Vinos y espumantes', 'icono': '🍷', 'descripcion': 'x'})
        cat.refresh_from_db()
        self.assertEqual(cat.nombre, 'Vinos y espumantes')
        self.assertContains(self.client.get(reverse('categorias')), 'Vinos y espumantes')

    def test_nombre_repetido(self):
        Categorias.objects.create(nombre='Vinos')
        resp = self.client.post(reverse('categoria_nueva'), {'nombre': 'VINOS', 'icono': '🍷'})
        self.assertContains(resp, 'Ya existe una categoría')

    def test_no_borra_categoria_con_productos(self):
        cat = Categorias.objects.create(nombre='Vinos')
        Productos.objects.create(nombre='Malbec', categoria=cat, precio=1, costo=1, activo=False)
        self.client.post(reverse('categoria_eliminar', args=[cat.id]))
        self.assertTrue(Categorias.objects.filter(id=cat.id).exists())
        self.assertTrue(Productos.objects.filter(nombre='Malbec').exists())

    def test_borra_categoria_vacia(self):
        cat = Categorias.objects.create(nombre='Promos')
        self.client.post(reverse('categoria_eliminar', args=[cat.id]))
        self.assertFalse(Categorias.objects.filter(id=cat.id).exists())


class MetodosDelModeloTests(TestConUsuario):

    def setUp(self):
        super().setUp()
        self.producto = Productos.objects.create(nombre='IPA', precio=1000, costo=400, stock=5)
        self.mesa = Mesas.objects.create(numero=7, estado='OCUPADA')
        self.pedido = Pedidos.objects.create(mesa=self.mesa)

    def test_descontar_mas_de_lo_que_hay_lanza_error(self):
        with self.assertRaises(StockInsuficiente):
            self.producto.descontar_stock(6)
        self.assertEqual(self.producto.stock, 5)

    def test_agregar_producto_calcula_subtotal_y_total(self):
        self.pedido.agregar_producto(self.producto, 2)
        self.pedido.agregar_producto(self.producto, 1)
        detalle = self.pedido.detallepedido_set.get()
        self.assertEqual((detalle.cantidad, detalle.subtotal, self.pedido.total), (3, 3000, 3000))

    def test_cancelar_devuelve_stock_y_libera_mesa(self):
        self.pedido.agregar_producto(self.producto, 4)
        self.pedido.cancelar()
        self.producto.refresh_from_db()
        self.mesa.refresh_from_db()
        self.assertEqual((self.producto.stock, self.mesa.estado), (5, 'LIBRE'))
        with self.assertRaises(PedidoCerrado):
            self.pedido.cancelar()

    def test_cambiar_estado_invalido(self):
        with self.assertRaises(EstadoInvalido):
            self.pedido.cambiar_estado('ENTREGADO')


class HistorialStockTests(BaseBarTest):
    def movimientos(self):
        return list(MovimientosInventario.objects.order_by('id').values_list('tipo', 'cantidad', 'stock_resultante'))

    def test_cada_operacion_del_pedido_queda_registrada(self):
        self.agregar(4)
        detalle = DetallePedido.objects.get()
        self.client.post(reverse('editar_detalle', args=[detalle.id]), {'cantidad': 6})
        self.client.post(reverse('editar_detalle', args=[detalle.id]), {'cantidad': 5})
        self.client.post(reverse('cancelar_pedido', args=[self.pedido.id]))

        self.assertEqual(self.movimientos(), [
            ('VENTA', -4, 6),
            ('VENTA', -2, 4),
            ('DEVOLUCION', 1, 5),
            ('DEVOLUCION', 5, 10),
        ])
        self.assertTrue(all(m.pedido_id == self.pedido.id for m in MovimientosInventario.objects.all()))

    def test_editar_sin_cambiar_cantidad_no_registra_nada(self):
        self.agregar(2)
        detalle = DetallePedido.objects.get()
        self.client.post(reverse('editar_detalle', args=[detalle.id]), {'cantidad': 2})
        self.assertEqual(MovimientosInventario.objects.count(), 1)

    def test_reponer_queda_registrado_con_motivo(self):
        self.client.post(reverse('reponer_stock', args=[self.ipa.id]),
                         {'cantidad': 12, 'motivo': 'Compra a cervecería'})
        movimiento = MovimientosInventario.objects.get()
        self.assertEqual((movimiento.tipo, movimiento.cantidad, movimiento.stock_resultante), ('REPOSICION', 12, 22))
        self.assertEqual(movimiento.motivo, 'Compra a cervecería')

    def test_registrar_perdida(self):
        resp = self.client.post(reverse('ajustar_stock', args=[self.ipa.id]),
                                {'tipo': 'PERDIDA', 'cantidad': 3, 'motivo': 'Se rompieron'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.stock(), 7)
        movimiento = MovimientosInventario.objects.get()
        self.assertEqual((movimiento.tipo, movimiento.cantidad), ('PERDIDA', -3))
        self.assertEqual(movimiento.costo_total, 1200)

    def test_perdida_mayor_al_stock(self):
        resp = self.client.post(reverse('ajustar_stock', args=[self.ipa.id]),
                                {'tipo': 'PERDIDA', 'cantidad': 50, 'motivo': 'x'})
        self.assertContains(resp, 'Stock insuficiente')
        self.assertEqual(self.stock(), 10)
        self.assertFalse(MovimientosInventario.objects.exists())

    def test_ajuste_por_conteo_registra_la_diferencia(self):
        self.client.post(reverse('ajustar_stock', args=[self.ipa.id]),
                         {'tipo': 'AJUSTE', 'cantidad': 8, 'motivo': 'Conteo del lunes'})
        self.assertEqual(self.stock(), 8)
        self.assertEqual(self.movimientos(), [('AJUSTE', -2, 8)])

    def test_pagina_historial_con_filtros_y_resumen(self):
        self.agregar(4)
        self.ipa.reponer(10)
        lager = Productos.objects.create(nombre='Lager', precio=1, costo=1, stock=5)
        lager.registrar_perdida(1, 'rota')

        resp = self.client.get(reverse('historial_stock'))
        self.assertContains(resp, 'Lager')
        self.assertContains(resp, f'Pedido #{self.pedido.id}')

        resp = self.client.get(reverse('historial_stock'), {'producto': self.ipa.id, 'tipo': 'VENTA'})
        self.assertEqual(len(resp.context['movimientos']), 1)
        resumen = {total['etiqueta']: total['unidades'] for total in resp.context['resumen']}
        self.assertEqual(resumen['Venta'], -4)

    def test_filtros_invalidos_no_rompen(self):
        resp = self.client.get(reverse('historial_stock'), {'producto': 'abc', 'dias': 'x', 'page': '999'})
        self.assertEqual(resp.status_code, 200)


class ReservasTests(TestConUsuario):
    def setUp(self):
        super().setUp()
        self.mesa = Mesas.objects.create(numero=3, capacidad=4)
        self.ahora = timezone.now()

    def reservar(self, en_minutos, **extra):
        return Reservas.objects.create(
            mesa=self.mesa, nombre='Pérez', fecha_hora=self.ahora + timedelta(minutes=en_minutos), **extra,
        )

    def estado_mesa(self):
        Reservas.actualizar_estado_mesas()
        self.mesa.refresh_from_db()
        return self.mesa.estado

    def datos(self, en_minutos=120, **extra):
        fecha = timezone.localtime(self.ahora + timedelta(minutes=en_minutos))
        base = {'mesa': self.mesa.id, 'fecha_hora': fecha.strftime('%Y-%m-%dT%H:%M'),
                'nombre': 'Gómez', 'telefono': '', 'personas': 2, 'observaciones': ''}
        base.update(extra)
        return base

    def test_mesa_se_reserva_recien_una_hora_antes(self):
        self.reservar(en_minutos=180)
        self.assertEqual(self.estado_mesa(), 'LIBRE')
        Reservas.objects.update(fecha_hora=self.ahora + timedelta(minutes=45))
        self.assertEqual(self.estado_mesa(), 'RESERVADA')

    def test_si_no_llegan_vence_y_se_libera(self):
        reserva = self.reservar(en_minutos=10)
        self.assertEqual(self.estado_mesa(), 'RESERVADA')
        Reservas.objects.update(fecha_hora=self.ahora - timedelta(minutes=40))
        self.assertEqual(self.estado_mesa(), 'LIBRE')
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, 'VENCIDA')

    def test_mesa_ocupada_no_se_toca(self):
        self.mesa.ocupar()
        self.reservar(en_minutos=10)
        self.assertEqual(self.estado_mesa(), 'OCUPADA')

    def test_llego_libera_la_mesa_y_abre_pedido_con_esa_mesa(self):
        reserva = self.reservar(en_minutos=5)
        self.assertEqual(self.estado_mesa(), 'RESERVADA')

        resp = self.client.post(reverse('reserva_llego', args=[reserva.id]))
        self.assertTrue(resp.url.startswith(f"{reverse('iniciar_pedido')}?mesa={self.mesa.id}"))
        self.assertEqual(self.estado_mesa(), 'LIBRE')

        pagina = self.client.get(resp.url)
        self.assertContains(pagina, f'name="mesa" id="id_mesa" value="{self.mesa.id}"')

        self.client.post(reverse('iniciar_pedido'), {'tipo': 'MESA', 'mesa': self.mesa.id})
        self.assertEqual(self.estado_mesa(), 'OCUPADA')

    def test_cancelar_libera_la_mesa_y_no_se_cancela_dos_veces(self):
        reserva = self.reservar(en_minutos=5)
        self.client.post(reverse('reserva_cancelar', args=[reserva.id]))
        self.assertEqual(self.estado_mesa(), 'LIBRE')
        with self.assertRaises(ReservaNoActiva):
            Reservas.objects.get(id=reserva.id).cancelar()

    def test_crear_reserva_desde_el_formulario(self):
        resp = self.client.post(reverse('reserva_nueva'), self.datos())
        self.assertRedirects(resp, reverse('reservas'))
        self.assertContains(self.client.get(reverse('reservas')), 'Gómez')

    def test_no_acepta_reservas_superpuestas(self):
        self.reservar(en_minutos=120)
        resp = self.client.post(reverse('reserva_nueva'), self.datos(en_minutos=180))
        self.assertContains(resp, 'ya está reservada')
        self.assertEqual(Reservas.objects.count(), 1)
        self.client.post(reverse('reserva_nueva'), self.datos(en_minutos=250))
        self.assertEqual(Reservas.objects.count(), 2)

    def test_no_acepta_mas_personas_que_la_capacidad(self):
        resp = self.client.post(reverse('reserva_nueva'), self.datos(personas=6))
        self.assertContains(resp, 'es para 4 personas')

    def test_no_acepta_fechas_pasadas(self):
        resp = self.client.post(reverse('reserva_nueva'), self.datos(en_minutos=-120))
        self.assertContains(resp, 'ya pasó')

    def test_editar_no_choca_consigo_misma(self):
        reserva = self.reservar(en_minutos=120)
        resp = self.client.post(reverse('reserva_editar', args=[reserva.id]), self.datos(en_minutos=150))
        self.assertRedirects(resp, reverse('reservas'))

    def test_la_tarjeta_de_la_mesa_muestra_la_reserva(self):
        self.reservar(en_minutos=10)
        resp = self.client.get(reverse('mesas'))
        self.assertContains(resp, 'Pérez')


class ObservacionesPedidoTests(BaseBarTest):
    def test_se_cargan_al_iniciar_el_pedido(self):
        Mesas.objects.create(numero=9)
        self.client.post(reverse('iniciar_pedido'), {'tipo': 'BARRA', 'observaciones': 'Sin hielo'})
        self.assertEqual(Pedidos.objects.latest('id').observaciones, 'Sin hielo')

    def test_se_editan_desde_el_ticket(self):
        self.client.post(reverse('pedido_observaciones', args=[self.pedido.id]), {'observaciones': '  Sin cebolla '})
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.observaciones, 'Sin cebolla')
        self.assertContains(self.client.get(reverse('pedido')), 'title="Sin cebolla"')

    def test_pedido_cerrado_no_se_edita(self):
        self.agregar(1)
        self.cobrar()
        self.client.post(reverse('pedido_observaciones', args=[self.pedido.id]), {'observaciones': 'x'})
        self.pedido.refresh_from_db()
        self.assertFalse(self.pedido.observaciones)

    def test_solo_post(self):
        resp = self.client.get(reverse('pedido_observaciones', args=[self.pedido.id]))
        self.assertEqual(resp.status_code, 405)

    def test_la_reserva_pasa_sus_datos_al_pedido(self):
        mesa = Mesas.objects.create(numero=20, capacidad=6)
        reserva = Reservas.objects.create(mesa=mesa, nombre='Ana', personas=5, observaciones='Cumpleaños',
                                          fecha_hora=timezone.now() + timedelta(minutes=5))
        resp = self.client.post(reverse('reserva_llego', args=[reserva.id]))
        pagina = self.client.get(resp.url)
        self.assertContains(pagina, 'Reserva de Ana (5 personas) - Cumpleaños')


class PuntosClientesTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.cliente = Clientes.objects.create(nombre='Ana')
        self.pedido.cliente = self.cliente
        self.pedido.save()

    def puntos(self):
        self.cliente.refresh_from_db()
        return self.cliente.puntos

    def test_un_punto_por_pedido_sin_importar_el_monto(self):
        self.agregar(9)
        self.assertEqual(self.puntos(), 0)
        self.cobrar()
        self.assertEqual(self.puntos(), 1)

        barato = Pedidos.objects.create(cliente=self.cliente, tipo='BARRA')
        barato.entregar()
        self.assertEqual(self.puntos(), 2)

    def test_cancelado_no_suma(self):
        self.agregar(3)
        self.client.post(reverse('cancelar_pedido', args=[self.pedido.id]))
        self.assertEqual(self.puntos(), 0)

    def test_entregar_dos_veces_no_suma_dos_veces(self):
        self.agregar(3)
        self.cobrar()
        self.cobrar()
        self.assertEqual(self.puntos(), 1)

    def test_pedido_sin_cliente_entrega_igual(self):
        otro = Pedidos.objects.create(tipo='BARRA')
        otro.entregar()
        self.assertEqual(otro.estado, 'ENTREGADO')

    def test_recalcular_desde_los_pedidos_viejos(self):
        Pedidos.objects.create(cliente=self.cliente, estado='ENTREGADO', total=2500)
        Pedidos.objects.create(cliente=self.cliente, estado='ENTREGADO', total=1999)
        Pedidos.objects.create(cliente=self.cliente, estado='CANCELADO', total=9000)
        self.cliente.recalcular_puntos()
        self.assertEqual(self.puntos(), 2)

    def test_ficha_del_cliente(self):
        self.agregar(3)
        self.pedido.refresh_from_db()
        self.pedido.entregar()
        resp = self.client.get(reverse('cliente_detalle', args=[self.cliente.id]))
        self.assertEqual(resp.context['resumen']['cantidad_pedidos'], 1)
        self.assertEqual(resp.context['resumen']['total_gastado'], 3000)
        self.assertEqual(list(resp.context['productos_favoritos'])[0]['producto__nombre'], 'IPA')

    def test_ficha_de_cliente_sin_pedidos(self):
        nuevo = Clientes.objects.create(nombre='Beto')
        resp = self.client.get(reverse('cliente_detalle', args=[nuevo.id]))
        self.assertContains(resp, 'Todavía no tiene pedidos entregados')

    def test_ticket_avisa_cuantos_puntos_suma(self):
        self.agregar(2)
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'suma puntos al entregarse')


class CajaTests(BaseBarTest):
    def caja_actual(self):
        return Cajas.objects.get(id=self.caja.id)

    def test_cobrar_registra_la_venta_y_entrega_el_pedido(self):
        self.agregar(3)
        self.cobrar('DEBITO')

        self.pedido.refresh_from_db()
        self.mesa.refresh_from_db()
        venta = MovimientosCaja.objects.get()
        self.assertEqual(self.pedido.estado, 'ENTREGADO')
        self.assertEqual(self.mesa.estado, 'LIBRE')
        self.assertEqual(venta.tipo, 'VENTA')
        self.assertEqual(venta.monto, 3000)
        self.assertEqual(venta.medio_de_pago, 'DEBITO')
        self.assertEqual(venta.pedido, self.pedido)
        self.assertEqual(venta.usuario, self.usuario)

    def test_sin_caja_abierta_no_se_cobra(self):
        self.agregar(2)
        self.caja.cerrar(1000)
        respuesta = self.cobrar()

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'PENDIENTE')
        self.assertEqual(MovimientosCaja.objects.count(), 0)
        self.assertRedirects(respuesta, reverse('ticket_pedido', args=[self.pedido.id]))
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'abrí la caja')

    def test_sin_medio_de_pago_no_se_cobra(self):
        self.agregar(1)
        self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]))
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'PENDIENTE')

    def test_cobrar_dos_veces_registra_una_sola_venta(self):
        self.agregar(1)
        self.cobrar()
        self.cobrar()
        self.assertEqual(MovimientosCaja.objects.count(), 1)

    def test_no_se_abren_dos_cajas(self):
        with self.assertRaises(CajaYaAbierta):
            Cajas.abrir(500, self.usuario)
        self.client.post(reverse('caja_abrir'), {'monto_inicial': 500})
        self.assertEqual(Cajas.objects.count(), 1)

    def test_abrir_desde_la_pantalla_guarda_el_usuario(self):
        self.caja.cerrar(1000)
        self.client.post(reverse('caja_abrir'), {'monto_inicial': 2500})
        caja_nueva = Cajas.caja_abierta()
        self.assertEqual(caja_nueva.monto_inicial, 2500)
        self.assertEqual(caja_nueva.usuario, self.usuario)

    def test_efectivo_esperado_suma_ventas_e_ingresos_y_resta_egresos_en_efectivo(self):
        self.agregar(2)
        self.cobrar('EFECTIVO')
        otro_pedido = Pedidos.objects.create(tipo='BARRA')
        otro_pedido.agregar_producto(self.ipa, 1)
        otro_pedido.cobrar('CREDITO')

        url = reverse('caja_movimiento')
        self.client.post(url, {'tipo': 'INGRESO', 'monto': 300, 'medio_de_pago': 'EFECTIVO', 'descripcion': 'Cambio'})
        self.client.post(url, {'tipo': 'EGRESO', 'monto': 500, 'medio_de_pago': 'EFECTIVO', 'descripcion': 'Hielo'})

        totales = self.caja.total_por_medio_de_pago()
        self.assertEqual(totales['EFECTIVO'], 2000 + 300 - 500)
        self.assertEqual(totales['CREDITO'], 1000)
        self.assertEqual(totales['QR'], 0)
        self.assertEqual(self.caja.total_ventas(), 3000)
        self.assertEqual(self.caja.calcular_efectivo_esperado(), 1000 + 1800)
        self.assertEqual(MovimientosCaja.objects.get(descripcion='Hielo').monto, -500)

    def test_movimiento_sin_descripcion_no_se_registra(self):
        self.client.post(reverse('caja_movimiento'), {'tipo': 'EGRESO', 'monto': 500, 'medio_de_pago': 'EFECTIVO'})
        self.assertEqual(MovimientosCaja.objects.count(), 0)

    def test_cerrar_guarda_el_arqueo(self):
        self.agregar(2)
        self.cobrar('EFECTIVO')
        respuesta = self.client.post(reverse('caja_cerrar'), {'efectivo_contado': 2900, 'observaciones': ' Faltan 100 '})

        caja_cerrada = self.caja_actual()
        self.assertRedirects(respuesta, reverse('caja_detalle', args=[caja_cerrada.id]))
        self.assertEqual(caja_cerrada.estado, 'CERRADA')
        self.assertEqual(caja_cerrada.efectivo_esperado, 3000)
        self.assertEqual(caja_cerrada.monto_final, 2900)
        self.assertEqual(caja_cerrada.diferencia, -100)
        self.assertEqual(caja_cerrada.observaciones, 'Faltan 100')
        self.assertIsNotNone(caja_cerrada.fecha_cierre)

    def test_caja_cerrada_no_acepta_movimientos(self):
        self.caja.cerrar(1000)
        with self.assertRaises(CajaCerrada):
            self.caja.registrar_ingreso(100, 'EFECTIVO', 'Cambio')
        with self.assertRaises(CajaCerrada):
            self.caja.cerrar(1000)

    def test_las_pantallas_responden(self):
        self.agregar(1)
        self.cobrar('QR')
        self.assertContains(self.client.get(reverse('caja')), 'Cerrar caja')
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'QR / Mercado Pago')

        self.caja.cerrar(900)
        self.assertContains(self.client.get(reverse('caja')), 'Abrir caja')
        self.assertContains(self.client.get(reverse('cajas_historial')), str(self.caja))
        self.assertContains(self.client.get(reverse('caja_detalle', args=[self.caja.id])), 'faltante')


class TicketYComandaTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.fernet = Productos.objects.create(nombre='Fernet', precio=3000, costo=1000, stock=10)

    def enviar_comanda(self):
        return self.client.post(reverse('enviar_comanda', args=[self.pedido.id]))

    def test_configuracion_unica_con_valores_por_defecto(self):
        configuracion = Configuracion.actual()
        self.assertEqual(Configuracion.actual().id, configuracion.id)
        self.assertEqual(Configuracion.objects.count(), 1)
        self.assertFalse(configuracion.imprimir_ticket_al_cobrar)
        self.assertEqual(configuracion.ancho_del_papel, 80)

    def test_ticket_muestra_productos_total_y_medio_de_pago(self):
        self.agregar(2)
        respuesta_abierto = self.client.get(reverse('ticket_impreso', args=[self.pedido.id]))
        self.assertContains(respuesta_abierto, 'TODAVÍA SIN COBRAR')
        self.assertContains(respuesta_abierto, 'no válido como factura')

        self.cobrar('TRANSFERENCIA')
        respuesta = self.client.get(reverse('ticket_impreso', args=[self.pedido.id]))
        self.assertContains(respuesta, 'IPA')
        self.assertContains(respuesta, 'Mesa 1')
        self.assertContains(respuesta, 'Transferencia')
        self.assertNotContains(respuesta, 'window.print());')

    def test_sin_impresora_cobrar_vuelve_a_la_lista(self):
        self.agregar(1)
        self.assertRedirects(self.cobrar(), reverse('pedido'))

    def test_con_impresora_cobrar_abre_el_ticket_y_lo_imprime(self):
        Configuracion.objects.update_or_create(id=1, defaults={'imprimir_ticket_al_cobrar': True})
        self.agregar(1)
        url_ticket = reverse('ticket_impreso', args=[self.pedido.id]) + '?imprimir=1'
        self.assertRedirects(self.cobrar(), url_ticket)
        self.assertContains(self.client.get(url_ticket), 'window.print());')

    def test_comanda_manda_solo_lo_nuevo(self):
        self.agregar(2)
        self.agregar(1, self.fernet)
        primera = self.enviar_comanda()
        self.assertContains(primera, '2 x IPA')
        self.assertContains(primera, '1 x Fernet')

        self.agregar(3)
        segunda = self.enviar_comanda()
        self.assertContains(segunda, '3 x IPA')
        self.assertNotContains(segunda, 'Fernet')

    def test_sin_nada_nuevo_no_se_manda_comanda(self):
        self.agregar(1)
        self.pedido.enviar_comanda()
        with self.assertRaises(NadaParaComandar):
            self.pedido.enviar_comanda()
        self.assertRedirects(self.enviar_comanda(), reverse('ticket_pedido', args=[self.pedido.id]))

    def test_unidades_sin_comandar(self):
        self.agregar(2)
        self.agregar(1, self.fernet)
        self.assertEqual(self.pedido.unidades_sin_comandar, 3)
        self.pedido.enviar_comanda()
        self.assertEqual(self.pedido.unidades_sin_comandar, 0)
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'Imprimir comanda')

    def test_pedido_cerrado_no_manda_comanda(self):
        self.agregar(1)
        self.cobrar()
        self.enviar_comanda()
        self.assertEqual(DetallePedido.objects.get().cantidad_comandada, 0)

    def test_comanda_lleva_observaciones_y_se_imprime_si_esta_activado(self):
        Configuracion.objects.update_or_create(id=1, defaults={'imprimir_comanda_al_enviar': True})
        self.pedido.actualizar_observaciones('Sin hielo')
        self.agregar(1)
        respuesta = self.enviar_comanda()
        self.assertContains(respuesta, 'Sin hielo')
        self.assertContains(respuesta, 'window.print());')

    def test_reimprimir_comanda_completa_no_marca_nada(self):
        self.agregar(2)
        self.pedido.enviar_comanda()
        self.agregar(1)
        respuesta = self.client.get(reverse('comanda_completa', args=[self.pedido.id]))
        self.assertContains(respuesta, '3 x IPA')
        self.assertEqual(self.pedido.unidades_sin_comandar, 1)

    def test_guardar_configuracion(self):
        respuesta = self.client.post(reverse('configuracion'), {
            'nombre_del_bar': 'Contracultura', 'direccion': 'Calle 123', 'telefono': '',
            'pie_del_ticket': 'Volvé pronto', 'ancho_del_papel': 58, 'imprimir_ticket_al_cobrar': 'on',
        })
        self.assertRedirects(respuesta, reverse('configuracion'))
        configuracion = Configuracion.actual()
        self.assertTrue(configuracion.imprimir_ticket_al_cobrar)
        self.assertFalse(configuracion.imprimir_comanda_al_enviar)
        self.assertEqual(configuracion.ancho_del_papel, 58)
        self.assertContains(self.client.get(reverse('ticket_impreso', args=[self.pedido.id])), 'Calle 123')


HORA_ARGENTINA = ZoneInfo('America/Argentina/Buenos_Aires')
VIERNES_19_HS = datetime(2026, 12, 18, 19, 0, tzinfo=HORA_ARGENTINA)
VIERNES_17_HS = datetime(2026, 12, 18, 17, 0, tzinfo=HORA_ARGENTINA)


class PromocionesTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.tragos = Categorias.objects.create(nombre='Tragos')
        self.fernet = Productos.objects.create(nombre='Fernet', categoria=self.tragos, precio=3000, costo=1000, stock=20)
        self.happy_hour = Promocion.objects.create(
            nombre='Happy hour cervezas', tipo='PRECIO_FIJO', precio_fijo=600,
            dias='0,1,2,3,4', hora_desde=time(18), hora_hasta=time(21),
        )
        self.happy_hour.categorias.add(self.categoria)
        self.dos_por_uno = Promocion.objects.create(
            nombre='2x1 tragos', tipo='DOS_POR_UNO', dias='4,5', hora_desde=time(22), hora_hasta=time(2),
        )
        self.dos_por_uno.categorias.add(self.tragos)

    def agregar_a_las(self, momento, cantidad, producto=None):
        with patch('django.utils.timezone.now', return_value=momento):
            return self.agregar(cantidad, producto)

    def test_horario_dias_y_medianoche(self):
        self.assertTrue(self.happy_hour.esta_vigente(VIERNES_19_HS))
        self.assertFalse(self.happy_hour.esta_vigente(VIERNES_17_HS))
        self.assertFalse(self.happy_hour.esta_vigente(VIERNES_19_HS.replace(hour=21)))
        self.assertFalse(self.happy_hour.esta_vigente(VIERNES_19_HS + timedelta(days=1)))
        self.assertTrue(self.dos_por_uno.esta_vigente(VIERNES_19_HS.replace(hour=23, minute=30)))
        self.assertTrue(self.dos_por_uno.esta_vigente(VIERNES_19_HS.replace(day=19, hour=1)))
        self.assertFalse(self.dos_por_uno.esta_vigente(VIERNES_19_HS.replace(day=19, hour=2)))

    def test_happy_hour_cobra_el_precio_fijo(self):
        self.agregar_a_las(VIERNES_19_HS, 3)
        detalle = DetallePedido.objects.get()
        self.pedido.refresh_from_db()
        self.assertEqual(detalle.promocion, self.happy_hour)
        self.assertEqual(detalle.descuento, (1000 - 600) * 3)
        self.assertEqual(detalle.subtotal, 1800)
        self.assertEqual(self.pedido.total, 1800)
        self.assertEqual(self.pedido.total_descuentos, 1200)

    def test_fuera_de_horario_va_a_precio_normal_en_otra_linea(self):
        self.agregar_a_las(VIERNES_17_HS, 1)
        self.agregar_a_las(VIERNES_19_HS, 2)
        self.agregar_a_las(VIERNES_19_HS, 1)

        sin_promo = DetallePedido.objects.get(promocion=None)
        con_promo = DetallePedido.objects.get(promocion=self.happy_hour)
        self.assertEqual((sin_promo.cantidad, sin_promo.subtotal), (1, 1000))
        self.assertEqual((con_promo.cantidad, con_promo.subtotal), (3, 1800))

    def test_dos_por_uno_regala_uno_cada_dos_del_mismo_trago(self):
        un_rato_despues_de_medianoche = VIERNES_19_HS.replace(day=19, hour=0, minute=30)
        self.agregar_a_las(un_rato_despues_de_medianoche, 3, self.fernet)
        detalle = DetallePedido.objects.get()
        self.assertEqual(detalle.descuento, 3000)
        self.assertEqual(detalle.subtotal, 6000)

        detalle.cambiar_cantidad(4)
        self.assertEqual(detalle.descuento, 6000)
        self.assertEqual(detalle.subtotal, 6000)
        self.assertEqual(self.stock(self.fernet), 16)

    def test_promocion_desactivada_no_se_aplica(self):
        self.happy_hour.alternar_activa()
        self.agregar_a_las(VIERNES_19_HS, 1)
        self.assertIsNone(DetallePedido.objects.get().promocion)

    def test_producto_suelto_en_promocion(self):
        self.dos_por_uno.productos.add(self.ipa)
        self.assertEqual(Promocion.vigente_para(self.ipa, VIERNES_19_HS.replace(hour=23)), self.dos_por_uno)

    def test_precio_fijo_mayor_al_de_lista_no_cobra_de_mas(self):
        self.assertEqual(self.happy_hour.descuento_para(500, 2), 0)

    def test_el_ticket_muestra_el_descuento(self):
        self.agregar_a_las(VIERNES_19_HS, 2)
        ticket = self.client.get(reverse('ticket_impreso', args=[self.pedido.id]))
        self.assertContains(ticket, 'Happy hour cervezas')
        self.assertContains(ticket, 'Descuentos')
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'de descuento')

    def test_la_ganancia_usa_el_precio_con_descuento(self):
        self.agregar_a_las(VIERNES_19_HS, 2)
        self.cobrar()
        resumen = resumen_general(obtener_dataframe_ventas(dias=3650), 3650)
        self.assertEqual(resumen['facturacion_total'], 1200)
        self.assertEqual(resumen['ganancia_total'], 1200 - 800)

    def test_crear_promocion_desde_la_pantalla(self):
        respuesta = self.client.post(reverse('promocion_nueva'), {
            'nombre': 'Happy hour artesanales', 'tipo': 'PRECIO_FIJO', 'precio_fijo': 2500,
            'categorias': [self.categoria.id], 'dias': [0, 4], 'hora_desde': '18:00', 'hora_hasta': '20:30', 'activa': 'on',
        })
        self.assertRedirects(respuesta, reverse('promociones'))
        promocion = Promocion.objects.get(nombre='Happy hour artesanales')
        self.assertEqual(promocion.dias, '0,4')
        self.assertEqual(promocion.texto_de_dias, 'Lunes, Viernes')
        self.assertEqual((promocion.hora_desde, promocion.hora_hasta), (time(18), time(20, 30)))
        formulario_edicion = self.client.get(reverse('promocion_editar', args=[promocion.id]))
        self.assertContains(formulario_edicion, '<option value="18:00" selected>18:00</option>', html=True)
        self.assertContains(formulario_edicion, '<option value="23:45">23:45</option>', html=True)
        self.assertNotContains(formulario_edicion, 'type="time"')
        self.assertNotContains(formulario_edicion, '<select name="productos"')

    def test_validaciones_del_formulario(self):
        respuesta = self.client.post(reverse('promocion_nueva'), {
            'nombre': 'Sin nada', 'tipo': 'PRECIO_FIJO', 'dias': [0], 'hora_desde': '18:00', 'hora_hasta': '20:00',
        })
        self.assertContains(respuesta, 'Poné el precio que se cobra durante la promo.')
        self.assertContains(respuesta, 'Elegí al menos una categoría o un producto.')
        self.assertEqual(Promocion.objects.count(), 2)

    def test_pantalla_activar_y_eliminar(self):
        self.assertContains(self.client.get(reverse('promociones')), '2x1 tragos')
        self.client.post(reverse('promocion_activar', args=[self.dos_por_uno.id]))
        self.dos_por_uno.refresh_from_db()
        self.assertFalse(self.dos_por_uno.activa)

        self.agregar_a_las(VIERNES_19_HS, 1)
        self.cobrar()
        self.client.post(reverse('promocion_eliminar', args=[self.happy_hour.id]))
        detalle = DetallePedido.objects.get()
        self.assertIsNone(detalle.promocion)
        self.assertEqual(detalle.subtotal, 600)


class ErroresCorregidosTests(BaseBarTest):
    def crear_promocion(self, **extra):
        datos = {
            'nombre': 'Happy hour', 'tipo': 'PRECIO_FIJO', 'precio_fijo': 600,
            'dias': '0,1,2,3,4,5,6', 'hora_desde': time(0), 'hora_hasta': time(0),
        }
        promocion = Promocion.objects.create(**{**datos, **extra})
        promocion.categorias.add(self.categoria)
        return promocion

    def test_cancelar_devuelve_todo_el_stock_con_el_mismo_producto_en_dos_lineas(self):
        self.agregar(2)
        self.crear_promocion()
        self.agregar(3)
        self.assertEqual(self.pedido.detallepedido_set.count(), 2)
        self.client.post(reverse('cancelar_pedido', args=[self.pedido.id]))
        self.assertEqual(self.stock(), 10)

    def test_doble_click_en_cobrar_registra_una_sola_venta(self):
        self.agregar(1)
        primer_click = Pedidos.objects.get(id=self.pedido.id)
        segundo_click = Pedidos.objects.get(id=self.pedido.id)
        primer_click.cobrar('EFECTIVO')
        with self.assertRaises(PedidoCerrado):
            segundo_click.cobrar('EFECTIVO')
        self.assertEqual(MovimientosCaja.objects.count(), 1)

    def test_doble_click_en_quitar_devuelve_el_stock_una_sola_vez(self):
        self.agregar(4)
        primer_click = DetallePedido.objects.get()
        segundo_click = DetallePedido.objects.get()
        primer_click.quitar()
        with self.assertRaises(DetallePedido.DoesNotExist):
            segundo_click.quitar()
        self.assertEqual(self.stock(), 10)

    def test_dos_ventas_al_mismo_tiempo_descuentan_las_dos(self):
        primera_copia = Productos.objects.get(id=self.ipa.id)
        segunda_copia = Productos.objects.get(id=self.ipa.id)
        primera_copia.descontar_stock(3)
        segunda_copia.descontar_stock(4)
        self.assertEqual(self.stock(), 3)

    def test_no_se_cobra_un_pedido_vacio(self):
        self.cobrar()
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'PENDIENTE')
        self.assertEqual(MovimientosCaja.objects.count(), 0)

    def test_promocion_de_madrugada_pertenece_al_dia_en_que_empezo(self):
        promocion = self.crear_promocion(dias='5', hora_desde=time(22), hora_hasta=time(2))
        sabado_a_la_una = VIERNES_19_HS.replace(day=19, hour=1)
        domingo_a_la_una = VIERNES_19_HS.replace(day=20, hour=1)
        self.assertFalse(promocion.esta_vigente(sabado_a_la_una))
        self.assertTrue(promocion.esta_vigente(domingo_a_la_una))

    def test_cambio_de_precio_va_en_otra_linea(self):
        self.agregar(1)
        Productos.objects.update(precio=1500)
        self.agregar(1)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, 2500)

    def test_no_se_elimina_una_promocion_usada_en_un_pedido_abierto(self):
        promocion = self.crear_promocion()
        self.agregar(1)
        self.client.post(reverse('promocion_eliminar', args=[promocion.id]))
        self.assertTrue(Promocion.objects.filter(id=promocion.id).exists())
        self.cobrar()
        self.client.post(reverse('promocion_eliminar', args=[promocion.id]))
        self.assertFalse(Promocion.objects.filter(id=promocion.id).exists())
        self.assertEqual(DetallePedido.objects.get().descuento, 400)

    def test_promocion_con_precio_negativo_no_se_guarda(self):
        self.client.post(reverse('promocion_nueva'), {
            'nombre': 'Mala', 'tipo': 'PRECIO_FIJO', 'precio_fijo': '-100', 'categorias': [self.categoria.id],
            'dias': ['4'], 'hora_desde': '18:00', 'hora_hasta': '21:00', 'activa': 'on',
        })
        self.assertFalse(Promocion.objects.exists())

    def test_editar_promocion_conserva_sus_productos_inactivos(self):
        promocion = self.crear_promocion()
        promocion.productos.add(self.ipa)
        self.ipa.alternar_activo()
        pagina = self.client.get(reverse('promocion_editar', args=[promocion.id]))
        self.assertIn(self.ipa, pagina.context['formulario'].fields['productos'].queryset)

    def test_lo_que_se_vuelve_a_sumar_despues_de_bajar_va_a_la_cocina(self):
        self.agregar(3)
        self.pedido.enviar_comanda()
        DetallePedido.objects.get().cambiar_cantidad(1)
        DetallePedido.objects.get().cambiar_cantidad(2)
        self.assertEqual(self.pedido.unidades_sin_comandar, 1)

    def test_reserva_de_noche_aparece_en_su_dia(self):
        zona_horaria = ZoneInfo('America/Argentina/Buenos_Aires')
        manana = timezone.localdate() + timedelta(days=1)
        Reservas.objects.create(
            mesa=self.mesa, nombre='Pérez', fecha_hora=datetime.combine(manana, time(22), tzinfo=zona_horaria),
        )
        self.assertContains(self.client.get(reverse('reservas')), manana.strftime('%d/%m/%Y'))

    def test_llego_la_reserva_y_la_mesa_sigue_ocupada(self):
        reserva = Reservas.objects.create(mesa=self.mesa, nombre='Pérez', fecha_hora=timezone.now())
        self.client.post(reverse('reserva_llego', args=[reserva.id]))
        reserva.refresh_from_db()
        self.assertTrue(reserva.activa)

    def test_pedido_de_barra_no_ocupa_una_mesa(self):
        mesa_libre = Mesas.objects.create(numero=2)
        self.client.post(reverse('iniciar_pedido'), {'tipo': 'BARRA', 'mesa': mesa_libre.id})
        mesa_libre.refresh_from_db()
        self.assertEqual(mesa_libre.estado, 'LIBRE')

    def test_buscar_por_numero_encuentra_la_mesa(self):
        mesa_77 = Mesas.objects.create(numero=77)
        pedido_de_la_mesa = Pedidos.objects.create(mesa=mesa_77)
        pagina = self.client.get(reverse('pedido'), {'q': '77'})
        self.assertIn(pedido_de_la_mesa, pagina.context['pedidos'])

    def test_buscar_un_simbolo_raro_no_rompe(self):
        self.assertEqual(self.client.get(reverse('pedido'), {'q': '²'}).status_code, 200)

    def test_dashboard_cuenta_los_pedidos_que_cruzan_la_medianoche(self):
        self.agregar(1)
        Pedidos.objects.update(fecha_creacion=timezone.now() - timedelta(days=1))
        self.assertEqual(self.client.get(reverse('dashboard')).context['pedidos_abiertos_count'], 1)
        self.cobrar()
        self.assertEqual(self.client.get(reverse('dashboard')).context['total_facturado_hoy'], 1000)

    def test_producto_con_stock_de_sobra_no_figura_como_bajo(self):
        pagina = self.client.get(reverse('reponer'), {'modo': 'todos'})
        self.assertNotContains(pagina, '>Bajo<')
        self.assertNotContains(self.client.get(reverse('reponer_stock', args=[self.ipa.id])), '(Bajo)')

    def test_perdida_de_cero_unidades_no_se_acepta(self):
        respuesta = self.client.post(
            reverse('ajustar_stock', args=[self.ipa.id]), {'tipo': 'PERDIDA', 'cantidad': 0, 'motivo': 'nada'},
        )
        self.assertEqual(respuesta.status_code, 200)

    def test_los_mensajes_de_error_se_ven_en_rojo(self):
        cliente = Clientes.objects.create(nombre='Ana')
        Pedidos.objects.create(cliente=cliente)
        respuesta = self.client.post(reverse('eliminar_cliente', args=[cliente.id]), follow=True)
        self.assertContains(respuesta, 'alert-danger')

    def test_nombre_con_html_no_rompe_analytics(self):
        Productos.objects.update(nombre='</script><b>IPA')
        self.agregar(1)
        self.cobrar()
        self.assertNotContains(self.client.get(reverse('analytics')), '</script><b>IPA')

    def test_dias_sin_ventas_aparecen_en_cero(self):
        self.agregar(1)
        self.cobrar()
        ventas = ventas_por_dia(obtener_dataframe_ventas(7), 7)
        self.assertEqual(len(ventas['labels']), 7)
        self.assertEqual(ventas['valores'], [0, 0, 0, 0, 0, 0, 1000])

    def test_borrar_una_categoria_nunca_borra_sus_productos(self):
        with self.assertRaises(ProtectedError):
            self.categoria.delete()
        self.assertTrue(Productos.objects.filter(id=self.ipa.id).exists())


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class LoginTests(TestCase):
    def setUp(self):
        User.objects.create_user(username='mozo', password='clave-de-prueba')

    def test_sin_login_redirige_al_login(self):
        for url in ['/', reverse('pedido'), reverse('producto'), reverse('historial_stock'), reverse('reservas')]:
            resp = self.client.get(url)
            self.assertRedirects(resp, f"{reverse('login')}?next={url}", fetch_redirect_response=False)

    def test_sin_login_no_se_puede_modificar_nada(self):
        pedido = Pedidos.objects.create(tipo='BARRA')
        self.client.post(reverse('cancelar_pedido', args=[pedido.id]))
        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, 'PENDIENTE')

    def test_login_correcto_vuelve_a_la_pagina_pedida(self):
        resp = self.client.post(reverse('login'), {
            'username': 'mozo', 'password': 'clave-de-prueba', 'next': reverse('pedido'),
        })
        self.assertRedirects(resp, reverse('pedido'))

    def test_login_incorrecto(self):
        resp = self.client.post(reverse('login'), {'username': 'mozo', 'password': 'otra'})
        self.assertContains(resp, 'Usuario o contraseña incorrectos')

    def test_salir(self):
        self.client.login(username='mozo', password='clave-de-prueba')
        self.assertContains(self.client.get(reverse('mesas')), 'mozo')
        resp = self.client.post(reverse('logout'))
        self.assertRedirects(resp, reverse('login'))
        self.assertEqual(self.client.get('/').status_code, 302)

    def test_la_pagina_de_login_carga_sin_estar_logueado(self):
        self.assertEqual(self.client.get(reverse('login')).status_code, 200)


class FiltrosYAccesosTests(BaseBarTest):
    def test_reponer_filtra_por_la_categoria_elegida(self):
        tragos = Categorias.objects.create(nombre='Tragos')
        fernet = Productos.objects.create(nombre='Fernet', categoria=tragos, precio=3000, costo=1000, stock=20)
        pagina = self.client.get(reverse('reponer'), {'modo': 'todos', 'categoria': tragos.id})
        self.assertEqual(pagina.context['productos'], [fernet])

    def test_reponer_ordena_al_tocar_cada_columna(self):
        tragos = Categorias.objects.create(nombre='Tragos')
        Productos.objects.create(nombre='Fernet', categoria=tragos, precio=3000, costo=1000, stock=20, stock_minimo=2)
        Productos.objects.create(nombre='Agua', precio=500, costo=100, stock=1, stock_minimo=8)
        orden_esperado = {
            'producto': ['Agua', 'Fernet', 'IPA'],
            'categoria': ['Agua', 'IPA', 'Fernet'],
            'stock': ['Agua', 'IPA', 'Fernet'],
            'minimo': ['Fernet', 'IPA', 'Agua'],
            'diferencia': ['Fernet', 'IPA', 'Agua'],
            'precio': ['Agua', 'IPA', 'Fernet'],
        }
        for columna, nombres in orden_esperado.items():
            for sentido, esperados in {'asc': nombres, 'desc': nombres[::-1]}.items():
                pagina = self.client.get(reverse('reponer'), {'modo': 'todos', 'orden': columna, 'sentido': sentido})
                self.assertEqual([producto.nombre for producto in pagina.context['productos']], esperados)

    def test_tocar_de_nuevo_la_misma_columna_invierte_el_orden(self):
        pagina = self.client.get(reverse('reponer'), {'modo': 'todos', 'orden': 'stock', 'sentido': 'asc'})
        self.assertContains(pagina, 'orden=stock&sentido=desc')
        self.assertContains(pagina, 'orden=precio&sentido=asc')

    def test_reponer_con_categoria_invalida_muestra_todas(self):
        pagina = self.client.get(reverse('reponer'), {'modo': 'todos', 'categoria': 'x'})
        self.assertEqual(pagina.context['productos'], [self.ipa])

    def test_cada_mesa_lleva_a_donde_corresponde(self):
        libre = Mesas.objects.create(numero=2)
        reservada = Mesas.objects.create(numero=3)
        Reservas.objects.create(mesa=reservada, nombre='Pérez', fecha_hora=timezone.now() + timedelta(minutes=10))
        pagina = self.client.get(reverse('mesas'))
        urls = {mesa['numero']: mesa['url'] for mesa in pagina.context['mesas']}
        self.assertEqual(urls, {
            1: reverse('ticket_pedido', args=[self.pedido.id]),
            2: f"{reverse('iniciar_pedido')}?mesa={libre.id}",
            3: reverse('reservas'),
        })
        self.assertContains(pagina, f'href="{urls[1]}"')


class CargaRapidaTests(BaseBarTest):
    def botones(self):
        pagina = self.client.get(reverse('ticket_pedido', args=[self.pedido.id]))
        return pagina, {fila['producto'].nombre: fila for fila in pagina.context['productos_para_cargar']}

    def test_muestra_precio_y_stock_de_cada_producto(self):
        pagina, botones = self.botones()
        self.assertContains(pagina, f'name="producto" value="{self.ipa.id}"')
        self.assertContains(pagina, '$1.000')
        self.assertContains(pagina, 'Quedan 10')
        self.assertFalse(botones['IPA']['agotado'])

    def test_los_agotados_no_se_pueden_tocar_y_los_inactivos_no_aparecen(self):
        Productos.objects.update(stock=0)
        Productos.objects.create(nombre='Vieja', precio=1, costo=1, stock=5, activo=False)
        pagina, botones = self.botones()
        self.assertEqual(list(botones), ['IPA'])
        self.assertTrue(botones['IPA']['agotado'])
        self.assertContains(pagina, 'Agotado')

    def test_avisa_la_misma_promocion_que_despues_se_cobra(self):
        promocion = Promocion.objects.create(
            nombre='Happy hour', tipo='PRECIO_FIJO', precio_fijo=600, hora_desde=time(0), hora_hasta=time(0),
        )
        promocion.categorias.add(self.categoria)
        sin_categoria = Productos.objects.create(nombre='Agua', precio=500, costo=100, stock=5)
        pagina, botones = self.botones()
        self.assertEqual(botones['IPA']['promocion'], Promocion.vigente_para(self.ipa))
        self.assertIsNone(botones['Agua']['promocion'])
        self.assertIsNone(Promocion.vigente_para(sin_categoria))


class DividirLaCuentaTests(BaseBarTest):
    def pagar(self, forma, medio_de_pago='EFECTIVO', **datos):
        return self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]), {
            'medio_de_pago': medio_de_pago, 'forma': forma, **datos,
        })

    def montos(self):
        return [pago.monto for pago in self.pedido.pagos]

    def test_partes_iguales_suman_justo_el_total(self):
        Productos.objects.update(precio=Decimal('1000.50'))
        self.agregar(1)
        for personas in (3, 2, 1):
            self.pedido.refresh_from_db()
            self.assertTrue(self.pedido.abierto)
            self.pagar('PARTES', personas=personas)
        self.pedido.refresh_from_db()
        self.assertEqual(self.montos(), [Decimal('334'), Decimal('334'), Decimal('332.50')])
        self.assertEqual(self.pedido.estado, 'ENTREGADO')
        self.mesa.refresh_from_db()
        self.assertEqual(self.mesa.estado, 'LIBRE')

    def test_parte_en_efectivo_y_parte_con_qr(self):
        self.agregar(3)
        self.pagar('MONTO', monto=1200)
        self.cobrar('QR')
        totales = self.caja.total_por_medio_de_pago()
        self.assertEqual((totales['EFECTIVO'], totales['QR']), (1200, 1800))
        self.assertEqual(self.caja.calcular_efectivo_esperado(), 2200)
        self.caja.cerrar(2200)
        historial = self.client.get(reverse('cajas_historial'))
        self.assertEqual(historial.context['cajas'][0].cantidad_ventas, 1)

    def test_por_consumo_no_se_paga_dos_veces_lo_mismo(self):
        agua = Productos.objects.create(nombre='Agua', precio=500, costo=100, stock=5)
        self.agregar(2)
        self.agregar(1, agua)
        cervezas = self.pedido.detallepedido_set.get(producto=self.ipa)
        self.pagar('CONSUMO', **{f'unidades_{cervezas.id}': 2})
        self.assertEqual(self.montos(), [2000])
        self.pagar('CONSUMO', **{f'unidades_{cervezas.id}': 1})
        self.assertEqual(self.montos(), [2000])
        self.pagar('CONSUMO', **{f'unidades_{self.pedido.detallepedido_set.get(producto=agua).id}': 1})
        self.pedido.refresh_from_db()
        self.assertEqual((self.montos(), self.pedido.estado), ([2000, 500], 'ENTREGADO'))

    def test_por_consumo_con_dos_por_uno_no_pierde_centavos(self):
        promocion = Promocion.objects.create(nombre='2x1', tipo='DOS_POR_UNO', hora_desde=time(0), hora_hasta=time(0))
        promocion.productos.add(self.ipa)
        self.agregar(3)
        detalle = self.pedido.detallepedido_set.get()
        for _ in range(3):
            self.pagar('CONSUMO', **{f'unidades_{detalle.id}': 1})
        self.assertEqual(self.montos(), [Decimal('666.67'), Decimal('666.66'), Decimal('666.67')])
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'ENTREGADO')

    def test_no_se_cobra_de_mas_ni_datos_vacios(self):
        self.agregar(1)
        for datos in ({'forma': 'MONTO', 'monto': 1001}, {'forma': 'MONTO'}, {'forma': 'PARTES'}, {'forma': 'CONSUMO'}, {'forma': 'OTRA'}):
            with self.subTest(datos):
                self.pagar(**datos)
                self.assertEqual(self.montos(), [])
        with self.assertRaises(MontoInvalido):
            self.pedido.cobrar_monto(0, 'EFECTIVO')

    def test_dos_pantallas_no_cobran_la_misma_parte(self):
        self.agregar(2)
        self.pagar('PARTES', personas=2, falta_en_pantalla=2000)
        respuesta = self.pagar('PARTES', personas=2, falta_en_pantalla=2000)
        self.assertEqual(self.montos(), [1000])
        self.assertIn('La cuenta cambió', str(list(get_messages(respuesta.wsgi_request))[-1]))

    def test_con_pagos_no_se_cancela_ni_se_baja_del_total_pagado(self):
        self.agregar(3)
        self.pagar('MONTO', monto=2500)
        self.pedido.refresh_from_db()
        with self.assertRaises(PedidoConPagos):
            self.pedido.cancelar()
        with self.assertRaises(PagosSuperanElTotal):
            self.pedido.detallepedido_set.get().restar_una()
        self.assertEqual((self.stock(), self.pedido.detallepedido_set.get().cantidad), (7, 3))

    def test_lo_ya_pagado_no_se_quita(self):
        self.agregar(2)
        detalle = self.pedido.detallepedido_set.get()
        self.pagar('CONSUMO', **{f'unidades_{detalle.id}': 1})
        detalle.restar_una()
        for accion in (detalle.quitar, lambda: detalle.cambiar_cantidad(0)):
            with self.assertRaises(UnidadesYaPagadas):
                accion()
        self.pedido.refresh_from_db()
        self.assertEqual((self.pedido.falta_pagar, self.pedido.abierto), (0, True))
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'Ya está todo pago')
        self.cobrar()
        self.pedido.refresh_from_db()
        self.assertEqual((self.montos(), self.pedido.estado), ([1000], 'ENTREGADO'))

    def test_devolver_los_pagos_deja_la_caja_en_cero_y_permite_cancelar(self):
        self.agregar(2)
        detalle = self.pedido.detallepedido_set.get()
        self.pagar('CONSUMO', 'QR', **{f'unidades_{detalle.id}': 1})
        self.pagar('MONTO', monto=300)
        self.client.post(reverse('devolver_pagos', args=[self.pedido.id]))
        self.assertEqual(set(self.caja.total_por_medio_de_pago().values()), {0})
        self.assertNotContains(self.client.get(reverse('ticket_impreso', args=[self.pedido.id])), 'Pagó con')
        detalle.refresh_from_db()
        self.assertEqual(detalle.cantidad_pagada, 0)
        self.pedido.cancelar()
        self.assertEqual(self.stock(), 10)

    def test_el_ticket_muestra_cada_pago_y_lo_que_falta(self):
        self.agregar(2)
        self.pagar('MONTO', 'DEBITO', monto=500)
        ticket = self.client.get(reverse('ticket_impreso', args=[self.pedido.id]))
        for texto in ('Débito', '$500,00', 'FALTA', '$1.500,00'):
            self.assertContains(ticket, texto)


class BotonesDeCantidadTests(BaseBarTest):
    def tocar(self, accion):
        return self.client.post(reverse('cambiar_unidades', args=[self.pedido.detallepedido_set.first().id]), {'accion': accion})

    def test_sumar_y_restar_mueven_stock_y_total(self):
        self.agregar(1)
        self.tocar('sumar')
        self.pedido.refresh_from_db()
        self.assertEqual((self.stock(), self.pedido.total), (8, 2000))
        self.tocar('restar')
        self.tocar('restar')
        self.pedido.refresh_from_db()
        self.assertEqual((self.stock(), self.pedido.total), (9, 1000))

    def test_sumar_sin_stock_avisa(self):
        self.agregar(10)
        respuesta = self.tocar('sumar')
        self.assertIn('Stock insuficiente', str(list(get_messages(respuesta.wsgi_request))[0]))
        self.assertEqual(self.stock(), 0)

    def test_sumar_despues_de_la_promo_cobra_el_precio_normal(self):
        promocion = Promocion.objects.create(
            nombre='Happy', tipo='PRECIO_FIJO', precio_fijo=600, hora_desde=time(0), hora_hasta=time(0),
        )
        promocion.productos.add(self.ipa)
        self.agregar(1)
        promocion.alternar_activa()
        self.tocar('sumar')
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, 1600)


class CambioDeMesaTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.otra_mesa = Mesas.objects.create(numero=2)

    def test_pasar_a_una_mesa_libre(self):
        self.client.post(reverse('cambiar_de_mesa', args=[self.pedido.id]), {'mesa': self.otra_mesa.id})
        self.pedido.refresh_from_db()
        estados = list(Mesas.objects.order_by('numero').values_list('estado', flat=True))
        self.assertEqual((self.pedido.mesa, estados), (self.otra_mesa, ['LIBRE', 'OCUPADA']))

    def test_de_la_barra_a_una_mesa(self):
        pedido_de_barra = Pedidos.objects.create(tipo='BARRA')
        pedido_de_barra.cambiar_de_mesa(self.otra_mesa)
        self.assertEqual((pedido_de_barra.tipo, pedido_de_barra.mesa), ('MESA', self.otra_mesa))

    def test_no_pasa_a_una_mesa_ocupada_o_reservada(self):
        for estado in ('OCUPADA', 'RESERVADA'):
            Mesas.objects.filter(id=self.otra_mesa.id).update(estado=estado)
            with self.assertRaises(MesaNoDisponible):
                self.pedido.cambiar_de_mesa(self.otra_mesa)

    def test_juntar_pasa_productos_pagos_y_libera_la_mesa(self):
        self.agregar(2)
        self.pedido.cobrar_monto(500, 'QR')
        self.pedido.actualizar_observaciones('sin hielo')
        self.otra_mesa.ocupar()
        destino = Pedidos.objects.create(mesa=self.otra_mesa, tipo='MESA', estado='LISTO')
        destino.agregar_producto(self.ipa, 1)

        respuesta = self.client.post(reverse('juntar_pedidos', args=[self.pedido.id]), {'pedido_destino': destino.id})
        self.assertRedirects(respuesta, reverse('ticket_pedido', args=[destino.id]))
        destino.refresh_from_db()
        self.pedido.refresh_from_db()
        self.assertEqual((destino.total, destino.falta_pagar, destino.estado), (3000, 2500, 'PENDIENTE'))
        self.assertEqual(destino.observaciones, 'sin hielo')
        self.assertEqual((self.pedido.estado, self.pedido.total, self.stock()), ('CANCELADO', 0, 7))
        self.assertEqual(list(Mesas.objects.order_by('numero').values_list('estado', flat=True)), ['LIBRE', 'OCUPADA'])

        destino.devolver_pagos()
        destino.cancelar()
        self.assertEqual(self.stock(), 10)

    def test_no_se_junta_con_si_mismo_ni_con_uno_cerrado(self):
        with self.assertRaises(MismoPedido):
            self.pedido.juntar_con(self.pedido)
        cerrado = Pedidos.objects.create(tipo='BARRA', estado='ENTREGADO')
        with self.assertRaises(PedidoCerrado):
            self.pedido.juntar_con(cerrado)


class DevolverUnPagoTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.agregar(3)
        self.pedido.refresh_from_db()
        self.detalle = self.pedido.detallepedido_set.get()

    def test_devuelve_solo_ese_pago_con_su_medio_y_libera_sus_unidades(self):
        self.pedido.cobrar_monto(500, 'EFECTIVO')
        self.pedido.cobrar_consumo({self.detalle.id: 2}, 'QR')
        pago = self.pedido.pagos.get(medio_de_pago='QR')
        respuesta = self.client.post(reverse('devolver_un_pago', args=[pago.id]))
        self.assertRedirects(respuesta, reverse('ticket_pedido', args=[self.pedido.id]) + '#pagos')
        totales = self.caja.total_por_medio_de_pago()
        self.detalle.refresh_from_db()
        self.assertEqual((totales['EFECTIVO'], totales['QR'], self.detalle.cantidad_pagada), (500, 0, 0))
        self.assertEqual(self.pedido.falta_pagar, 2500)

    def test_un_pago_no_se_devuelve_dos_veces(self):
        pago = self.pedido.cobrar_monto(500, 'EFECTIVO')
        self.pedido.cobrar_monto(500, 'EFECTIVO')
        self.pedido.devolver_un_pago(pago)
        for pago_invalido in self.pedido.pagos.exclude(monto=500, devuelto=False):
            with self.assertRaises(PagoNoDevolvible):
                self.pedido.devolver_un_pago(pago_invalido)
        self.assertEqual(self.pedido.pagado, 500)

    def test_devolver_todos_despues_de_devolver_uno(self):
        pago = self.pedido.cobrar_monto(500, 'EFECTIVO')
        self.pedido.cobrar_consumo({self.detalle.id: 1}, 'EFECTIVO')
        self.pedido.devolver_un_pago(pago)
        self.pedido.devolver_pagos()
        self.assertEqual((self.pedido.pagado, self.caja.calcular_efectivo_esperado()), (0, 1000))
        self.assertFalse(any(pago.se_puede_devolver for pago in self.pedido.pagos))

    def test_no_se_devuelve_de_un_pedido_entregado(self):
        self.cobrar()
        self.client.post(reverse('devolver_un_pago', args=[self.pedido.pagos.get().id]))
        self.assertEqual(self.pedido.pagado, 3000)

    def test_devolver_y_volver_a_cobrar_por_consumo_no_deja_centavos(self):
        DetallePedido.objects.update(subtotal=2000)
        Pedidos.objects.update(total=2000)
        self.pedido.refresh_from_db()
        primero = self.pedido.cobrar_monto(1, 'EFECTIVO')
        self.pedido.devolver_un_pago(primero)
        for _ in range(2):
            self.pedido.cobrar_consumo({self.detalle.id: 1}, 'EFECTIVO')
        self.pedido.devolver_un_pago(self.pedido.pagos.filter(devuelto=False, monto__gt=0).first())
        for _ in range(2):
            self.pedido.cobrar_consumo({self.detalle.id: 1}, 'EFECTIVO')
        self.assertEqual((self.pedido.falta_pagar, self.pedido.estado), (0, 'ENTREGADO'))


class NotaPorProductoTests(BaseBarTest):
    def cargar(self, cantidad, nota):
        return self.client.post(
            reverse('ticket_pedido', args=[self.pedido.id]), {'producto': self.ipa.id, 'cantidad': cantidad, 'nota': nota},
        )

    def comanda(self):
        return self.client.post(reverse('enviar_comanda', args=[self.pedido.id]))

    def test_las_notas_se_suman_en_el_mismo_renglon_y_conservan_el_dos_por_uno(self):
        promocion = Promocion.objects.create(nombre='2x1', tipo='DOS_POR_UNO', hora_desde=time(0), hora_hasta=time(0))
        promocion.productos.add(self.ipa)
        self.cargar(1, 'sin cebolla')
        self.cargar(1, 'sin tomate')
        detalle = self.pedido.detallepedido_set.get()
        self.assertEqual((detalle.nota, detalle.subtotal), ('1 sin cebolla\n1 sin tomate', 1000))

    def test_la_comanda_lleva_solo_la_nota_nueva(self):
        self.cargar(1, 'sin cebolla')
        self.assertContains(self.comanda(), '1 sin cebolla')
        self.cargar(1, '')
        self.assertNotContains(self.comanda(), 'sin cebolla')
        self.cargar(1, 'sin tomate')
        ultima = self.comanda()
        self.assertContains(ultima, '1 sin tomate')
        self.assertNotContains(ultima, 'sin cebolla')

    def test_cambiar_la_nota_avisa_a_la_cocina(self):
        self.cargar(1, 'sin c')
        self.comanda()
        url_editar = reverse('editar_detalle', args=[self.pedido.detallepedido_set.get().id])
        self.client.post(url_editar, {'cantidad': 1, 'nota': '1 sin cebolla'})
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'cambió una nota')
        cambio = self.comanda()
        self.assertContains(cambio, 'CAMBIO: IPA')
        self.assertContains(cambio, '1 sin cebolla')
        self.client.post(url_editar, {'cantidad': 1, 'nota': ''})
        self.assertContains(self.comanda(), 'SIN LA NOTA ANTERIOR')
        self.assertRedirects(self.comanda(), reverse('ticket_pedido', args=[self.pedido.id]))

    def test_la_cuenta_del_cliente_no_muestra_la_nota(self):
        self.cargar(1, 'sin cebolla')
        self.assertNotContains(self.client.get(reverse('ticket_impreso', args=[self.pedido.id])), 'sin cebolla')
        self.assertContains(self.client.get(reverse('comanda_completa', args=[self.pedido.id])), '1 sin cebolla')


class AumentoDePreciosTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.datos = {'categoria': self.categoria.id, 'porcentaje': '12.5', 'redondeo': 100}
        self.agua = Productos.objects.create(nombre='Agua', precio=500, costo=100, stock=5)

    def vista_previa(self, **datos):
        return self.client.get(reverse('aumentar_precios'), {**self.datos, **datos})

    def aplicar(self, huella):
        return self.client.post(reverse('aumentar_precios'), {**self.datos, 'huella_de_precios': huella})

    def precio(self, producto):
        return Productos.objects.get(id=producto.id).precio

    def test_la_vista_previa_no_cambia_nada(self):
        previa = self.vista_previa()
        self.assertContains(previa, '$1.200,00')
        self.assertEqual(self.precio(self.ipa), 1000)

    def test_aplica_solo_a_la_categoria_y_una_sola_vez(self):
        self.agregar(1)
        huella = self.vista_previa().context['aumento'].huella_de_precios()
        self.aplicar(huella)
        self.assertEqual((self.precio(self.ipa), self.precio(self.agua)), (1200, 500))
        self.assertContains(self.aplicar(huella), 'Los precios cambiaron')
        self.assertEqual(self.precio(self.ipa), 1200)
        self.assertEqual(self.pedido.detallepedido_set.get().precio_unitario, 1000)

    def test_todas_las_categorias_sin_los_inactivos(self):
        vieja = Productos.objects.create(nombre='Vieja', precio=300, costo=1, stock=0, activo=False)
        self.datos['categoria'] = ''
        self.aplicar(self.vista_previa().context['aumento'].huella_de_precios())
        self.assertEqual([self.precio(producto) for producto in (self.ipa, self.agua, vieja)], [1200, 600, 300])

    def test_datos_invalidos(self):
        for porcentaje in ('', '0', '-10', '900', 'hola'):
            with self.subTest(porcentaje):
                self.assertIsNone(self.vista_previa(porcentaje=porcentaje).context['aumento'])


class RolesTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.agregar(2)
        self.cliente = Clientes.objects.create(nombre='Ana')

    def entrar_como(self, rol):
        usuario, _ = User.objects.get_or_create(username=f'persona-{rol}')
        Perfil.asignar(usuario, rol)
        self.client.force_login(usuario)
        return usuario

    def direccion_de(self, ruta):
        parametros = {nombre: 999999 for nombre in ruta.pattern.converters}
        return reverse(ruta.name, kwargs=parametros)

    @patch('bar_web.views.Backup.crear', return_value=Path('copia.sqlite3'))
    def test_cada_direccion_de_la_app_respeta_el_rol(self, crear_backup):
        rutas = [ruta for ruta in urlpatterns if ruta.name not in ('login', 'logout', 'dashboard')]
        for rol in Rol:
            self.entrar_como(rol)
            for ruta in rutas:
                permitida = rol == Rol.ENCARGADO or ruta.name in VISTAS_SEGUN_ROL[rol]
                for metodo in (self.client.get, self.client.post):
                    with self.subTest(rol=rol, vista=ruta.name, metodo=metodo.__name__):
                        self.assertEqual(metodo(self.direccion_de(ruta)).status_code != 403, permitida)

    def test_los_permisos_nombran_vistas_que_existen(self):
        nombres = {ruta.name for ruta in urlpatterns}
        self.assertEqual(VISTAS_DEL_CAJERO - nombres, set())
        self.assertEqual({vista for vista, _ in MENU} - nombres, set())

    def test_nadie_ve_enlaces_ni_botones_que_no_puede_usar(self):
        self.pedido.cobrar_monto(500, 'QR', self.usuario)
        listo = Pedidos.objects.create(tipo='BARRA', estado='LISTO')
        paginas = [reverse(nombre) for nombre in ('dashboard', 'pedido', 'cliente', 'mesas', 'reservas', 'iniciar_pedido')] + [
            reverse('ticket_pedido', args=[self.pedido.id]), reverse('ticket_pedido', args=[listo.id]),
            reverse('cliente_detalle', args=[self.cliente.id]), reverse('ticket_impreso', args=[self.pedido.id]),
        ]
        paginas_segun_rol = {Rol.COCINA: [reverse('cocina')], Rol.MOZO: paginas[1:], Rol.CAJERO: [*paginas, reverse('cocina'), reverse('caja'), reverse('caja_detalle', args=[self.caja.id])]}
        for rol, paginas_del_rol in paginas_segun_rol.items():
            self.entrar_como(rol)
            for pagina, navegador in product(paginas_del_rol, ('Mozilla/5.0 (Windows NT 10.0)', NAVEGADOR_DE_CELULAR)):
                contenido = self.client.get(pagina, headers={'user-agent': navegador}).content.decode()
                for direccion in set(re.findall(r'(?:href|action)="(/[^"#?]*)', contenido)):
                    if not direccion.startswith('/static/'):
                        with self.subTest(rol=rol, pagina=pagina, navegador=navegador, direccion=direccion):
                            self.assertIn(resolve(direccion).view_name, VISTAS_SEGUN_ROL[rol])

    def test_el_mozo_no_entra_a_la_cocina_ni_cambia_el_estado(self):
        self.entrar_como(Rol.MOZO)
        self.assertEqual(self.client.get(reverse('cocina')).status_code, 403)
        for vista in ('cocina_listo', 'cambiar_estado_pedido'):
            respuesta = self.client.post(reverse(vista, args=[self.pedido.id]), {'estado': 'LISTO'})
            self.assertEqual(respuesta.status_code, 403)
        self.assertNotContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'Preparando')

    def test_el_mozo_cobra_y_divide_pero_no_cancela_ni_devuelve(self):
        mozo = self.entrar_como(Rol.MOZO)
        url_cobrar = reverse('cerrar_pedido', args=[self.pedido.id])
        self.client.post(url_cobrar, {'medio_de_pago': 'QR', 'forma': 'PARTES', 'personas': 2})
        self.assertEqual(self.pedido.pagado, 1000)
        for url in (reverse('cancelar_pedido', args=[self.pedido.id]), reverse('devolver_pagos', args=[self.pedido.id]),
                    reverse('devolver_un_pago', args=[self.pedido.pagos.get().id])):
            self.assertContains(self.client.post(url), 'No podés entrar acá', status_code=403)
        self.assertEqual(self.pedido.pagado, 1000)
        self.client.post(url_cobrar, {'medio_de_pago': 'EFECTIVO'})
        self.pedido.refresh_from_db()
        self.assertEqual((self.pedido.estado, self.pedido.cerrado_por), ('ENTREGADO', mozo))

    def test_cada_rol_entra_a_su_pantalla_de_inicio(self):
        persona = User.objects.create_user('persona', password='clave-de-prueba')
        for rol in Rol:
            Perfil.asignar(persona, rol)
            self.client.logout()
            respuesta = self.client.post(
                reverse('login'), {'username': 'persona', 'password': 'clave-de-prueba'}, follow=True,
            )
            esperada = {Rol.COCINA: 'cocina', Rol.MOZO: 'mesas'}.get(rol, 'dashboard')
            self.assertEqual((respuesta.status_code, respuesta.resolver_match.view_name), (200, esperada))

    def test_la_cocina_prepara_pero_no_ve_nada_mas(self):
        self.entrar_como(Rol.COCINA)
        respuesta = self.client.get(reverse('cocina'))
        self.assertEqual(respuesta.context['menu'], [('cocina', 'Cocina')])
        self.assertNotContains(respuesta, '$')
        self.client.post(
            reverse('cambiar_estado_pedido', args=[self.pedido.id]), {'estado': 'PREPARANDO', 'next': reverse('cocina')},
        )
        detalle = self.pedido.detallepedido_set.get()
        self.client.post(reverse('cocina_listo', args=[self.pedido.id]), {'cantidades': f'{detalle.id}:{detalle.cantidad}'})
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'LISTO')
        self.assertEqual(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])).status_code, 403)

    def test_lo_facturado_lo_ve_solo_el_encargado(self):
        for rol, lo_ve in ((Rol.CAJERO, False), (Rol.ENCARGADO, True)):
            self.entrar_como(rol)
            self.assertEqual('Facturado hoy' in self.client.get('/').content.decode(), lo_ve)

    def test_el_cajero_ve_solo_la_ultima_caja(self):
        self.pedido.cobrar('EFECTIVO')
        cajero = self.entrar_como(Rol.CAJERO)
        self.client.post(reverse('caja_cerrar'), {'efectivo_contado': 3000})
        url_vieja = reverse('caja_detalle', args=[self.caja.id])
        self.assertEqual(self.client.get(url_vieja).status_code, 200)
        self.caja.refresh_from_db()
        self.assertEqual(self.caja.cerrada_por, cajero)
        nueva = Cajas.abrir(0, cajero)
        self.assertEqual(self.client.get(url_vieja).status_code, 403)
        self.assertEqual(self.client.get(reverse('caja_detalle', args=[nueva.id])).status_code, 200)

    def test_un_usuario_sin_perfil_es_mozo_y_el_superusuario_es_encargado(self):
        self.assertEqual(Perfil.rol_de(User.objects.create(username='nuevo')), Rol.MOZO)
        self.assertEqual(Perfil.rol_de(User.objects.create(username='jefe', is_superuser=True)), Rol.ENCARGADO)


class ResponsablesTests(BaseBarTest):
    def test_queda_quien_abrio_quien_saco_productos_y_quien_cancelo(self):
        self.client.post(reverse('iniciar_pedido'), {'tipo': 'BARRA'})
        self.pedido = Pedidos.objects.latest('id')
        self.agregar(3)
        detalle = self.pedido.detallepedido_set.get()
        self.client.post(reverse('cambiar_unidades', args=[detalle.id]), {'accion': 'restar'})
        self.client.post(reverse('cancelar_pedido', args=[self.pedido.id]))
        self.pedido.refresh_from_db()
        self.assertEqual((self.pedido.abierto_por, self.pedido.cerrado_por), (self.usuario, self.usuario))
        movimientos = MovimientosInventario.objects.filter(pedido=self.pedido)
        self.assertEqual({movimiento.usuario for movimiento in movimientos}, {self.usuario})
        self.assertEqual(movimientos.count(), 3)
        self.assertContains(self.client.get(reverse('ticket_pedido', args=[self.pedido.id])), 'Abierto por mozo')

    def test_queda_quien_movio_stock(self):
        self.client.post(reverse('reponer_stock', args=[self.ipa.id]), {'cantidad': 5})
        self.client.post(reverse('ajustar_stock', args=[self.ipa.id]), {'tipo': 'PERDIDA', 'cantidad': 1, 'motivo': 'rota'})
        self.assertEqual([m.usuario for m in MovimientosInventario.objects.all()], [self.usuario, self.usuario])
        self.assertContains(self.client.get(reverse('historial_stock')), 'mozo')


class UsuariosTests(TestConUsuario):
    CLAVE = 'una-clave-larga-de-prueba'

    def crear(self, rol='MOZO'):
        self.client.post(reverse('usuario_nuevo'), {
            'username': 'caro', 'first_name': 'Caro', 'rol': rol, 'password1': self.CLAVE, 'password2': self.CLAVE,
        })
        return User.objects.get(username='caro')

    def test_crear_editar_y_sacar_el_acceso(self):
        caro = self.crear('CAJERO')
        self.assertEqual(Perfil.rol_de(caro), Rol.CAJERO)
        self.assertTrue(self.client_class().login(username='caro', password=self.CLAVE))
        self.assertContains(self.client.get(reverse('usuarios')), 'Cajero')
        self.client.post(reverse('usuario_editar', args=[caro.id]), {'username': 'caro', 'first_name': 'Caro', 'rol': 'MOZO'})
        self.assertEqual(Perfil.rol_de(caro), Rol.MOZO)
        self.assertFalse(self.client_class().login(username='caro', password=self.CLAVE))

    def test_cambiar_la_clave_de_otro_y_la_propia_sin_perder_la_sesion(self):
        caro = self.crear()
        for usuario in (caro, self.usuario):
            nueva = {'new_password1': 'otra-clave-bien-larga', 'new_password2': 'otra-clave-bien-larga'}
            self.assertRedirects(self.client.post(reverse('usuario_clave', args=[usuario.id]), nueva), reverse('usuarios'))
        self.assertTrue(self.client_class().login(username='caro', password='otra-clave-bien-larga'))

    def test_no_se_toca_al_superusuario_ni_el_rol_propio(self):
        jefe = User.objects.create(username='jefe', is_superuser=True)
        for nombre, usuario in (('usuario_editar', jefe), ('usuario_clave', jefe), ('usuario_editar', self.usuario)):
            self.assertEqual(self.client.post(reverse(nombre, args=[usuario.id]), {}).status_code, 404)


class SinInternetTests(BaseBarTest):
    ARCHIVOS = ['vendor/bootstrap.min.css', 'vendor/bootstrap.bundle.min.js', 'vendor/chart.umd.js', 'assets/logo.png']

    def test_las_pantallas_no_piden_nada_a_internet(self):
        self.agregar(1)
        self.cobrar()
        paginas = [self.client.get(reverse(nombre)) for nombre in ('dashboard', 'analytics', 'pedido', 'caja')]
        self.client.logout()
        paginas.append(self.client.get(reverse('login')))
        for pagina in paginas:
            self.assertContains(pagina, '/static/vendor/bootstrap.min.css')
            self.assertNotContains(pagina, 'https://')

    def test_los_archivos_se_sirven_sin_login_y_con_debug_apagado(self):
        self.client.logout()
        for archivo in self.ARCHIVOS:
            self.assertEqual(self.client.get(f'/static/{archivo}').status_code, 200)


class BackupsTests(TransactionTestCase):
    def setUp(self):
        self.client.force_login(User.objects.create(username='mozo', is_superuser=True))
        carpeta_temporal = TemporaryDirectory()
        self.addCleanup(carpeta_temporal.cleanup)
        self.carpeta = Path(carpeta_temporal.name) / 'backups'
        self.extra = Path(carpeta_temporal.name) / 'pendrive'
        ajustes = override_settings(
            BACKUP_AUTOMATICO=True, CARPETA_DE_BACKUPS=self.carpeta, CARPETA_EXTRA_DE_BACKUPS=str(self.extra),
            CANTIDAD_DE_BACKUPS=3,
        )
        ajustes.enable()
        self.addCleanup(ajustes.disable)
        Backup.dia_del_ultimo_intento = None

    def cantidad(self, carpeta=None):
        return len(CarpetaDeBackups(carpeta or self.carpeta).archivos())

    def test_el_backup_tiene_los_datos_y_se_copia_a_la_segunda_carpeta(self):
        Clientes.objects.create(nombre='Ana')
        archivo = Backup.crear()
        for copia in (archivo, self.extra / archivo.name):
            conexion = sqlite3.connect(copia)
            self.assertEqual(conexion.execute('SELECT nombre FROM bar_web_clientes').fetchall(), [('Ana',)])
            conexion.close()

    def test_se_hace_uno_solo_por_dia_al_usar_la_app(self):
        for _ in range(3):
            self.client.get(reverse('cliente'))
        self.assertEqual(self.cantidad(), 1)
        Backup.dia_del_ultimo_intento = None
        self.client.get(reverse('cliente'))
        self.assertEqual(self.cantidad(), 1)

    def test_al_cerrar_la_caja_se_hace_otro(self):
        Cajas.abrir(1000, None)
        Backup.dia_del_ultimo_intento = timezone.localdate()
        self.client.post(reverse('caja_cerrar'), {'efectivo_contado': 1000})
        self.assertEqual(self.cantidad(), 1)

    def test_se_borran_solo_los_backups_mas_viejos(self):
        self.carpeta.mkdir()
        ajeno = self.carpeta / 'fotos.zip'
        ajeno.touch()
        for dia in range(1, 6):
            (self.carpeta / f'contracultura-2026-01-0{dia}_10-00-00.sqlite3').touch()
        nuevo = Backup.crear()
        nombres = [archivo.name for archivo in CarpetaDeBackups(self.carpeta).archivos()]
        self.assertEqual(nombres, [
            nuevo.name, 'contracultura-2026-01-05_10-00-00.sqlite3', 'contracultura-2026-01-04_10-00-00.sqlite3',
        ])
        self.assertTrue(ajeno.exists())

    def test_si_el_pendrive_no_esta_avisa_y_la_app_sigue(self):
        with override_settings(CARPETA_EXTRA_DE_BACKUPS=str(self.extra / 'no' / 'existe')):
            respuesta = self.client.get(reverse('cliente'))
        self.assertContains(respuesta, 'no se pudo copiar')
        self.assertEqual(self.cantidad(), 1)

    def test_sin_login_no_se_hace_nada(self):
        self.client.logout()
        self.client.get(reverse('login'))
        self.assertEqual(self.cantidad(), 0)

    def test_pantalla_y_backup_a_mano(self):
        Backup.dia_del_ultimo_intento = timezone.localdate()
        self.assertContains(self.client.get(reverse('backups')), 'Todavía no hay backups')
        respuesta = self.client.post(reverse('backup_crear'), follow=True)
        self.assertContains(respuesta, 'Backup guardado')
        self.assertEqual(self.cantidad(), 1)


class AbrirElBarTests(TestConUsuario):
    def test_los_celulares_entran_por_la_direccion_de_la_red(self):
        with override_settings(ALLOWED_HOSTS=['bar.local'], DIRECCION_PARA_CELULARES=''):
            abrir_bar.habilitar_celulares(settings, '192.168.0.10')
            self.assertEqual(settings.ALLOWED_HOSTS, ['bar.local', '127.0.0.1', 'localhost', '192.168.0.10'])
            self.assertEqual(self.client.get('/usuarios', headers={'host': '192.168.0.10:8000'}).status_code, 200)
            self.assertEqual(self.client.get('/usuarios', headers={'host': '192.168.0.99:8000'}).status_code, 400)
            respuesta = self.client.get('/usuarios', headers={'host': 'localhost'})
        self.assertContains(respuesta, 'http://192.168.0.10:8000/')

    def test_sin_red_usa_la_direccion_de_la_computadora(self):
        with patch('abrir_bar.socket.socket') as conexion:
            conexion.return_value.__enter__.return_value.connect.side_effect = OSError
            self.assertEqual(abrir_bar.direccion_en_la_red(), '127.0.0.1')

    def test_si_ya_esta_abierto_solo_abre_el_navegador(self):
        with patch('abrir_bar.ya_esta_abierto', return_value=True), patch('abrir_bar.webbrowser.open') as navegador:
            with self.assertRaises(SystemExit):
                abrir_bar.abrir()
        navegador.assert_called_once_with(abrir_bar.DIRECCION_LOCAL)

    def test_reconoce_una_base_actualizada(self):
        self.assertFalse(abrir_bar.faltan_migraciones())


class CocinaTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.papas = Productos.objects.create(nombre='Papas', categoria=self.categoria, precio=500, costo=100, stock=20)

    def pantalla(self):
        return self.client.get(reverse('cocina_pedidos'))

    def tocar_listo(self, cantidades):
        return self.client.post(reverse('cocina_listo', args=[self.pedido.id]), {'cantidades': cantidades})

    def cantidades_en_pantalla(self):
        return re.search(r'name="cantidades"\s+value="([^"]*)"', self.pantalla().content.decode())[1]

    def estado(self):
        self.pedido.refresh_from_db()
        return self.pedido.estado

    def test_muestra_productos_notas_y_observaciones(self):
        self.pedido.agregar_producto(self.papas, 2, 'sin sal')
        self.pedido.actualizar_observaciones('Traer todo junto')
        for vista in ('cocina', 'cocina_pedidos'):
            respuesta = self.client.get(reverse(vista))
            for texto in ('Mesa 1', '2 ×', 'Papas', '2 sin sal', 'Traer todo junto'):
                self.assertContains(respuesta, texto)

    def test_un_pedido_sin_productos_no_aparece(self):
        self.assertContains(self.pantalla(), 'No hay nada para preparar')

    def test_primero_el_que_mas_espera(self):
        self.agregar(1)
        otro = Pedidos.objects.create(tipo='BARRA')
        otro.agregar_producto(self.papas, 1)
        Pedidos.objects.filter(id=otro.id).update(entro_a_cocina=timezone.now() - timedelta(hours=1))
        self.assertEqual(list(Pedidos.en_cocina()), [otro, self.pedido])

    def test_preparar_y_listo(self):
        self.agregar(2)
        respuesta = self.client.post(
            reverse('cambiar_estado_pedido', args=[self.pedido.id]), {'estado': 'PREPARANDO', 'next': reverse('cocina')},
        )
        self.assertRedirects(respuesta, reverse('cocina'))
        self.assertEqual(self.estado(), 'PREPARANDO')
        self.assertRedirects(self.tocar_listo(self.cantidades_en_pantalla()), reverse('cocina'))
        self.assertEqual(self.estado(), 'LISTO')
        self.assertContains(self.pantalla(), 'No hay nada para preparar')

    def test_lo_que_se_agrega_a_un_pedido_listo_vuelve_a_cocina(self):
        self.agregar(2)
        self.pedido.cambiar_estado('LISTO')
        self.agregar(1)
        self.agregar(1, self.papas)
        self.assertEqual(self.estado(), 'PENDIENTE')
        self.assertEqual(
            [(detalle.producto.nombre, detalle.cantidad_para_preparar) for detalle in self.pedido.detalles_para_preparar],
            [('IPA', 1), ('Papas', 1)],
        )

    def test_listo_no_marca_lo_que_no_estaba_en_pantalla(self):
        self.agregar(2)
        en_pantalla = self.cantidades_en_pantalla()
        self.agregar(1)
        self.agregar(1, self.papas)
        for _ in range(2):
            self.tocar_listo(en_pantalla)
            self.assertEqual(self.estado(), 'PENDIENTE')
            self.assertEqual([detalle.cantidad_para_preparar for detalle in self.pedido.detalles_para_preparar], [1, 1])

    def test_quitar_lo_que_faltaba_deja_el_pedido_listo(self):
        self.agregar(2)
        self.pedido.cambiar_estado('LISTO')
        self.agregar(1, self.papas)
        self.pedido.detallepedido_set.get(producto=self.papas).quitar()
        self.assertEqual(self.estado(), 'LISTO')

    def test_volver_atras_un_pedido_listo_lo_manda_entero_a_cocina(self):
        self.agregar(2)
        self.pedido.cambiar_estado('LISTO')
        self.pedido.cambiar_estado('PREPARANDO')
        self.assertEqual(self.estado(), 'PREPARANDO')
        self.assertEqual(self.pedido.detalles_para_preparar.get().cantidad_para_preparar, 2)

    def test_un_pedido_cerrado_no_se_puede_marcar(self):
        self.agregar(1)
        en_pantalla = self.cantidades_en_pantalla()
        self.pedido.cancelar()
        self.tocar_listo(en_pantalla)
        self.assertEqual(self.estado(), 'CANCELADO')
        self.assertContains(self.pantalla(), 'No hay nada para preparar')

    def test_un_pedido_cobrado_sale_de_la_cocina(self):
        self.agregar(2)
        en_pantalla = self.cantidades_en_pantalla()
        self.cobrar()
        self.assertContains(self.pantalla(), 'No hay nada para preparar')
        self.tocar_listo(en_pantalla)
        self.assertEqual(self.estado(), 'ENTREGADO')

    def test_un_pago_parcial_no_lo_saca_de_la_cocina(self):
        self.agregar(2)
        self.pedido.cobrar_monto(500, 'EFECTIVO', self.usuario)
        self.assertContains(self.pantalla(), '2 ×')

    def test_un_pedido_listo_no_vuelve_a_cocina_al_cobrarlo(self):
        self.agregar(2)
        self.pedido.cambiar_estado('LISTO')
        self.cobrar()
        self.assertContains(self.pantalla(), 'No hay nada para preparar')

    def test_juntar_conserva_lo_que_ya_salio(self):
        self.agregar(2)
        self.pedido.cambiar_estado('LISTO')
        otro = Pedidos.objects.create(tipo='BARRA')
        otro.agregar_producto(self.papas, 1)
        self.pedido.juntar_con(otro)
        self.assertEqual([detalle.producto for detalle in otro.detalles_para_preparar], [self.papas])


class VariasPersonasALaVezTests(BaseBarTest):
    def test_una_mesa_no_se_abre_dos_veces(self):
        mesa_libre = Mesas.objects.create(numero=2)
        formularios = [iniciarPedidoForm({'tipo': 'MESA', 'mesa': mesa_libre.id}) for _ in range(2)]
        self.assertTrue(all(formulario.is_valid() for formulario in formularios))
        formularios[0].abrir_pedido(self.usuario)
        with self.assertRaises(MesaNoDisponible):
            formularios[1].abrir_pedido(self.usuario)
        self.assertEqual(mesa_libre.pedidos_set.count(), 1)

    def test_si_ganan_la_mesa_se_avisa_en_pantalla(self):
        mesa_libre = Mesas.objects.create(numero=2)
        with patch.object(Mesas, 'ocupar_si_esta_libre', side_effect=MesaNoDisponible(mesa_libre)):
            respuesta = self.client.post(reverse('iniciar_pedido'), {'tipo': 'MESA', 'mesa': mesa_libre.id})
        self.assertContains(respuesta, 'La mesa 2 no está libre')
        self.assertEqual(Pedidos.objects.count(), 1)

    def test_preparar_desde_una_pantalla_vieja_no_devuelve_el_pedido_a_cocina(self):
        self.agregar(2)
        self.pedido.cambiar_estado('LISTO')
        respuesta = self.client.post(reverse('cambiar_estado_pedido', args=[self.pedido.id]), {
            'estado': 'PREPARANDO', 'estado_en_pantalla': 'PENDIENTE', 'next': reverse('pedido'),
        }, follow=True)
        self.assertContains(respuesta, 'la pantalla estaba desactualizada')
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, 'LISTO')
        self.assertFalse(self.pedido.detalles_para_preparar.exists())

    def test_las_pantallas_mandan_el_estado_que_muestran(self):
        self.agregar(1)
        for direccion in (reverse('pedido'), reverse('cocina'), reverse('ticket_pedido', args=[self.pedido.id])):
            self.assertContains(self.client.get(direccion), 'name="estado_en_pantalla" value="PENDIENTE"')

    def test_editar_un_producto_no_pisa_lo_que_se_vendio_mientras_tanto(self):
        formulario = productoForm(
            {'nombre': 'IPA', 'categoria': self.categoria.id, 'precio': 2000, 'costo': 400, 'stock_minimo': 5, 'activo': 'on'},
            instance=Productos.objects.get(id=self.ipa.id),
        )
        self.assertTrue(formulario.is_valid())
        self.agregar(3)
        formulario.guardar_cambios()
        self.ipa.refresh_from_db()
        self.assertEqual((self.ipa.precio, self.ipa.stock), (2000, 7))

    def test_desactivar_un_producto_no_pisa_el_stock(self):
        producto_en_pantalla = Productos.objects.get(id=self.ipa.id)
        self.agregar(3)
        producto_en_pantalla.alternar_activo()
        self.ipa.refresh_from_db()
        self.assertEqual((self.ipa.activo, self.ipa.stock), (False, 7))


class DatosRarosTests(BaseBarTest):
    def test_una_promo_de_otro_producto_no_descuenta_uno_sin_categoria(self):
        sin_categoria = Productos.objects.create(nombre='Hielo', precio=1000, costo=100, stock=5)
        promocion = Promocion.objects.create(
            nombre='Solo IPA', tipo='PRECIO_FIJO', precio_fijo=1, hora_desde=time(0), hora_hasta=time(0),
        )
        promocion.productos.add(self.ipa)
        self.assertEqual(Promocion.vigente_para(self.ipa), promocion)
        self.assertIsNone(Promocion.vigente_para(sin_categoria))

    def test_un_backup_renombrado_a_mano_no_rompe_la_pantalla(self):
        with TemporaryDirectory() as carpeta, override_settings(CARPETA_DE_BACKUPS=carpeta):
            for nombre in ('contracultura-copia.sqlite3', 'contracultura-2026-01-02_03-04-05.sqlite3'):
                (Path(carpeta) / nombre).touch()
            respuesta = self.client.get(reverse('backups'))
        self.assertContains(respuesta, '02/01/2026')
        self.assertNotContains(respuesta, 'contracultura-copia')

    def test_reponer_una_cantidad_imposible_avisa(self):
        for campo in ('cantidad', 'nuevo_stock_minimo'):
            respuesta = self.client.post(reverse('reponer_stock', args=[self.ipa.id]), {'cantidad': 1, campo: '9' * 30})
            self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(self.stock(), 10)

    def test_una_direccion_de_vuelta_invalida_no_rompe(self):
        self.agregar(1)
        respuesta = self.client.post(
            reverse('cambiar_estado_pedido', args=[self.pedido.id]), {'estado': 'LISTO', 'next': 'cualquiera'},
        )
        self.assertEqual(respuesta.status_code, 302)

    def test_cocina_ignora_cantidades_sin_sentido(self):
        self.agregar(1)
        respuesta = self.client.post(reverse('cocina_listo', args=[self.pedido.id]), {'cantidades': '9' * 5000 + ':1'})
        self.assertRedirects(respuesta, reverse('cocina'))

    def test_agregar_sin_elegir_producto_avisa(self):
        respuesta = self.client.post(reverse('ticket_pedido', args=[self.pedido.id]), {'cantidad': 1})
        self.assertContains(respuesta, 'Producto: ')
        self.assertFalse(self.pedido.detallepedido_set.exists())


class CelularTests(BaseBarTest):
    def setUp(self):
        super().setUp()
        self.mesa = Mesas.objects.create(numero=77, capacidad=4)
        self.client = Client(headers={'user-agent': NAVEGADOR_DE_CELULAR})
        self.client.force_login(self.usuario)
        self.url_del_pedido = reverse('ticket_pedido', args=[self.pedido.id])

    def test_el_celular_usa_sus_pantallas_y_la_computadora_las_suyas(self):
        computadora = Client()
        computadora.force_login(self.usuario)
        for nombre in ('mesas', 'pedido', 'reservas', 'iniciar_pedido', 'cliente'):
            self.assertTemplateUsed(self.client.get(reverse(nombre)), f'celular/{nombre}.html')
            self.assertTemplateNotUsed(computadora.get(reverse(nombre)), f'celular/{nombre}.html')
        self.assertTemplateUsed(self.client.get(self.url_del_pedido), 'celular/ticket_pedido.html')

    def test_las_pantallas_sin_version_propia_tambien_abren(self):
        for nombre in ('agregar_cliente', 'reserva_nueva', 'cocina', 'caja', 'producto', 'dashboard'):
            respuesta = self.client.get(reverse(nombre))
            self.assertContains(respuesta, 'barra-inferior')
            self.assertNotContains(respuesta, 'class="sidebar"')

    def test_abrir_un_pedido_en_mesa_y_sin_mesa(self):
        url = reverse('iniciar_pedido')
        self.assertContains(self.client.get(url, {'mesa': self.mesa.id}), 'Mesa 77')
        self.client.post(url, {'tipo': 'MESA', 'mesa': self.mesa.id})
        self.assertTrue(Pedidos.objects.filter(mesa=self.mesa).exists())
        self.assertContains(self.client.get(url, {'tipo': 'BARRA'}), 'value="BARRA"')
        self.assertContains(self.client.get(url), 'Elegí primero una mesa libre')
        self.assertContains(self.client.get(url, {'tipo': 'CUALQUIERA'}), 'Elegí primero una mesa libre')

    def test_una_mesa_que_se_ocupo_mientras_tanto_avisa(self):
        self.mesa.ocupar_si_esta_libre()
        respuesta = self.client.post(reverse('iniciar_pedido'), {'tipo': 'MESA', 'mesa': self.mesa.id})
        self.assertContains(respuesta, 'no está libre')

    def test_la_mesa_muestra_cuando_el_pedido_esta_listo(self):
        self.mesa.ocupar_si_esta_libre()
        Pedidos.objects.create(mesa=self.mesa, estado='LISTO')
        self.assertContains(self.client.get(reverse('mesas')), '✓ Listo')
        self.assertContains(self.client.get(reverse('pedido')), 'Listos ·')

    def test_cuenta_lo_que_ya_esta_en_el_pedido(self):
        self.client.post(self.url_del_pedido, {'producto': self.ipa.id, 'cantidad': 2, 'nota': 'sin hielo'})
        respuesta = self.client.get(self.url_del_pedido)
        self.assertContains(respuesta, '<span class="ya-cargado">2</span>')
        self.assertContains(respuesta, 'sin hielo')

    def test_los_errores_al_agregar_se_ven(self):
        self.assertContains(self.client.post(self.url_del_pedido, {'cantidad': 1}), 'Producto: ')

    def test_al_cobrar_no_abre_el_ticket_para_imprimir(self):
        configuracion = Configuracion.actual()
        configuracion.imprimir_ticket_al_cobrar = True
        configuracion.save()
        self.agregar(1)
        self.assertRedirects(self.client.post(reverse('cerrar_pedido', args=[self.pedido.id]), {'medio_de_pago': 'EFECTIVO'}), reverse('pedido'))
