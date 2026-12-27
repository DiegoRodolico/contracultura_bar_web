from django.shortcuts import redirect, render

from .models import Perfil, Rol


VISTAS_DE_COCINA = frozenset({
    'login', 'logout', 'cocina', 'cocina_pedidos', 'cocina_listo', 'cambiar_estado_pedido',
})

VISTAS_DEL_MOZO = frozenset({
    'login', 'logout',
    'cliente', 'cliente_detalle', 'agregar_cliente',
    'mesas', 'mostrar_mesas',
    'reservas', 'reserva_nueva', 'reserva_editar', 'reserva_llego', 'reserva_cancelar',
    'pedido', 'iniciar_pedido', 'ticket_pedido', 'pedido_observaciones',
    'editar_detalle', 'eliminar_detalle', 'cambiar_unidades', 'cambiar_de_mesa', 'juntar_pedidos',
    'enviar_comanda', 'comanda_completa', 'ticket_impreso', 'cerrar_pedido',
})

VISTAS_DEL_CAJERO = VISTAS_DEL_MOZO | VISTAS_DE_COCINA | {
    'dashboard', 'caja', 'caja_abrir', 'caja_movimiento', 'caja_cerrar', 'caja_detalle', 'cancelar_pedido',
}

VISTAS_SEGUN_ROL = {
    Rol.COCINA: VISTAS_DE_COCINA,
    Rol.MOZO: VISTAS_DEL_MOZO,
    Rol.CAJERO: VISTAS_DEL_CAJERO,
}

PANTALLA_DE_INICIO = {
    Rol.COCINA: 'cocina',
    Rol.MOZO: 'mesas',
}

PESTANAS_DEL_CELULAR = ('mesas', 'pedido', 'reservas')

MENU = [
    ('dashboard', 'Dashboard'),
    ('producto', 'Productos'),
    ('reponer', 'Reponer stock'),
    ('historial_stock', 'Historial de stock'),
    ('cliente', 'Clientes'),
    ('mesas', 'Mesas'),
    ('reservas', 'Reservas'),
    ('pedido', 'Pedidos'),
    ('cocina', 'Cocina'),
    ('caja', 'Caja'),
    ('promociones', 'Promociones'),
    ('analytics', 'Analytics'),
    ('usuarios', 'Usuarios'),
    ('configuracion', 'Configuración'),
    ('backups', 'Backups'),
]


class Permisos:
    def __init__(self, usuario):
        self.rol = Perfil.rol_de(usuario)

    def __getitem__(self, vista):
        return self.rol == Rol.ENCARGADO or vista in VISTAS_SEGUN_ROL[self.rol]

    @property
    def menu(self):
        return [(vista, etiqueta) for vista, etiqueta in MENU if self[vista]]

    @property
    def pestanas(self):
        etiquetas = dict(self.menu)
        return [(vista, etiquetas[vista]) for vista in PESTANAS_DEL_CELULAR if vista in etiquetas]

    @property
    def resto_del_menu(self):
        return [(vista, etiqueta) for vista, etiqueta in self.menu if vista not in PESTANAS_DEL_CELULAR]

    @property
    def pantalla_de_inicio(self):
        return PANTALLA_DE_INICIO[self.rol]


class PermisosMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, vista, argumentos, parametros):
        if not request.user.is_authenticated or not getattr(vista, 'login_required', True):
            return None
        request.permisos = Permisos(request.user)
        if request.permisos[request.resolver_match.view_name]:
            return None
        if request.resolver_match.view_name == 'dashboard':
            return redirect(request.permisos.pantalla_de_inicio)
        return render(request, 'sin_permiso.html', status=403)


def permisos_en_plantillas(request):
    if not hasattr(request, 'permisos'):
        return {}
    return {
        'puede': request.permisos,
        'menu': request.permisos.menu,
        'pestanas': request.permisos.pestanas,
        'resto_del_menu': request.permisos.resto_del_menu,
        'rol': request.permisos.rol.label,
    }
