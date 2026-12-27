import os
import socket
import sys
import webbrowser
from threading import Timer

PUERTO = 8000
PERSONAS_A_LA_VEZ = 16
DIRECCION_LOCAL = f'http://127.0.0.1:{PUERTO}/'
DIRECCION_PARA_ENCONTRAR_LA_RED = ('192.0.2.1', 1)


def direccion_en_la_red():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as conexion:
        try:
            conexion.connect(DIRECCION_PARA_ENCONTRAR_LA_RED)
            return conexion.getsockname()[0]
        except OSError:
            return '127.0.0.1'


def ya_esta_abierto():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conexion:
        conexion.settimeout(1)
        return conexion.connect_ex(('127.0.0.1', PUERTO)) == 0


def faltan_migraciones():
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    ejecutor = MigrationExecutor(connection)
    return bool(ejecutor.migration_plan(ejecutor.loader.graph.leaf_nodes()))


def habilitar_celulares(settings, direccion):
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, '127.0.0.1', 'localhost', direccion]
    settings.DIRECCION_PARA_CELULARES = f'http://{direccion}:{PUERTO}/'


def abrir():
    if ya_esta_abierto():
        webbrowser.open(DIRECCION_LOCAL)
        sys.exit(f'El programa ya esta abierto en {DIRECCION_LOCAL}')

    os.environ['DEBUG'] = 'False'
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'bar_django.settings')

    from django.conf import settings
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application
    from waitress import serve

    aplicacion = StaticFilesHandler(get_wsgi_application())
    if faltan_migraciones():
        sys.exit('Falta actualizar la base. Copia db.sqlite3 y despues corre: python manage.py migrate')

    habilitar_celulares(settings, direccion_en_la_red())
    print('Contracultura Bar esta abierto. No cierres esta ventana mientras se use.')
    print(f'En esta computadora: {DIRECCION_LOCAL}')
    print(f'En los celulares:    {settings.DIRECCION_PARA_CELULARES}')
    Timer(1, webbrowser.open, [DIRECCION_LOCAL]).start()
    serve(aplicacion, host='0.0.0.0', port=PUERTO, threads=PERSONAS_A_LA_VEZ)


if __name__ == '__main__':
    abrir()
