import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from threading import Lock

from django.conf import settings
from django.contrib import messages
from django.db import connection
from django.utils import timezone

from .models import ErrorDelBar


class BackupFallido(ErrorDelBar):
    def __init__(self, motivo):
        super().__init__(f'No se pudo hacer el backup: {motivo}.')


class CopiaExtraFallida(ErrorDelBar):
    def __init__(self, carpeta):
        super().__init__(f'El backup se guardó en esta máquina, pero no se pudo copiar a {carpeta}. Fijate si está conectada.')


class CarpetaDeBackups:
    PATRON = 'contracultura-{0}{0}-{0}-{0}_{0}-{0}-{0}.sqlite3'.format('[0-9][0-9]')
    FORMATO_DEL_NOMBRE = 'contracultura-%Y-%m-%d_%H-%M-%S.sqlite3'

    def __init__(self, ruta):
        self.ruta = Path(ruta)

    def archivos(self):
        return sorted(self.ruta.glob(self.PATRON), reverse=True)

    def listar(self):
        return [
            {
                'nombre': archivo.name,
                'fecha': datetime.strptime(archivo.name, self.FORMATO_DEL_NOMBRE),
                'tamano': archivo.stat().st_size,
            }
            for archivo in self.archivos()
        ]

    def tiene_uno_de_hoy(self):
        return any(self.ruta.glob(f'contracultura-{timezone.localdate():%Y-%m-%d}_*.sqlite3'))

    def borrar_los_mas_viejos(self):
        for archivo in self.archivos()[settings.CANTIDAD_DE_BACKUPS:]:
            archivo.unlink()

    def guardar_base(self):
        self.ruta.mkdir(parents=True, exist_ok=True)
        archivo_final = self.ruta / timezone.localtime().strftime(self.FORMATO_DEL_NOMBRE)
        archivo_temporal = archivo_final.with_suffix('.incompleto')
        with closing(sqlite3.connect(archivo_temporal)) as copia:
            with closing(sqlite3.connect(connection.settings_dict['NAME'], uri=True)) as base:
                base.backup(copia)
            resultado = copia.execute('PRAGMA integrity_check').fetchone()[0]
        if resultado != 'ok':
            archivo_temporal.unlink()
            raise BackupFallido('la base de datos tiene errores')
        archivo_temporal.replace(archivo_final)
        self.borrar_los_mas_viejos()
        return archivo_final

    def recibir_copia(self, archivo):
        self.ruta.mkdir(exist_ok=True)
        archivo_temporal = (self.ruta / archivo.name).with_suffix('.incompleto')
        shutil.copyfile(archivo, archivo_temporal)
        archivo_temporal.replace(self.ruta / archivo.name)
        self.borrar_los_mas_viejos()


class Backup:
    turno = Lock()
    dia_del_ultimo_intento = None

    @classmethod
    def carpeta(cls):
        return CarpetaDeBackups(settings.CARPETA_DE_BACKUPS)

    @classmethod
    def crear(cls):
        try:
            archivo = cls.carpeta().guardar_base()
        except (OSError, sqlite3.Error) as error:
            raise BackupFallido(error) from error
        if settings.CARPETA_EXTRA_DE_BACKUPS:
            try:
                CarpetaDeBackups(settings.CARPETA_EXTRA_DE_BACKUPS).recibir_copia(archivo)
            except OSError as error:
                raise CopiaExtraFallida(settings.CARPETA_EXTRA_DE_BACKUPS) from error
        return archivo

    @classmethod
    def crear_y_avisar_si_falla(cls, request):
        if not settings.BACKUP_AUTOMATICO:
            return
        try:
            cls.crear()
        except ErrorDelBar as error:
            messages.error(request, str(error))

    @classmethod
    def hacer_el_del_dia(cls, request):
        hoy = timezone.localdate()
        if cls.dia_del_ultimo_intento == hoy:
            return
        with cls.turno:
            if cls.dia_del_ultimo_intento == hoy:
                return
            cls.dia_del_ultimo_intento = hoy
            if not cls.carpeta().tiene_uno_de_hoy():
                cls.crear_y_avisar_si_falla(request)


class BackupDiarioMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            Backup.hacer_el_del_dia(request)
        return self.get_response(request)
