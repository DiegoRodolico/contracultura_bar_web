# Actualizar la compu del bar (Windows)

Esta guía es para la compu que **ya tiene el programa instalado**. Si es una compu nueva, seguí la instalación del [README](README.md) y después volvé al paso 7.

Hacelo **con el bar cerrado**, con internet, y seguí los pasos en orden. Tus productos, pedidos, clientes y cajas se conservan.

## Qué trae esta versión

- Se abre con doble clic y se puede usar desde los celulares, con una app para Android y pantallas propias para el mozo.
- Usuarios con rol: mozo, cocina, cajero y encargado.
- Pantalla de cocina que se actualiza sola.
- Dividir la cuenta, cambiar de mesa, juntar pedidos y devolver un pago.
- Nota por producto, botones de + y −, y aumento de precios por porcentaje.
- Backup automático todos los días y al cerrar la caja.

---

## 1. Cerrar el programa

Cerrá la ventana negra donde está corriendo. Si no cierra, tocá **Ctrl + C** en esa ventana.

## 2. Abrir PowerShell en la carpeta del programa

1. Abrí la carpeta `contracultura_bar_web` en el Explorador de archivos. Es la que tiene adentro `manage.py` y `db.sqlite3`.
2. Hacé clic en la barra de direcciones de arriba, escribí `powershell` y apretá Enter.

Todos los comandos van en esa ventana, **de a uno**, con Enter después de cada uno.

## 3. Guardar una copia de los datos

```powershell
Copy-Item db.sqlite3 db-antes-de-actualizar.sqlite3
```

Fijate que en la carpeta haya aparecido `db-antes-de-actualizar.sqlite3` y **copialo también a un pendrive**. No sigas sin esa copia.

Después anotá en un papel lo que muestra este comando. Es la versión que tenés ahora, por si hay que volver atrás:

```powershell
git rev-parse --short HEAD
```

## 4. Revisar que esté todo en condiciones

```powershell
venv\Scripts\python.exe --version
```

Tiene que decir **3.12 o más**. Si dice que no encuentra el archivo o la versión es más vieja, mirá [Falta la carpeta venv o Python es viejo](#falta-la-carpeta-venv-o-python-es-viejo).

```powershell
git status --short
```

Lo normal es que no muestre nada, o solo líneas que empiezan con `??`. Si alguna empieza con `M`, mirá [Hay archivos modificados](#hay-archivos-modificados).

## 5. Bajar la versión nueva

```powershell
git pull
```

```powershell
venv\Scripts\python.exe -m pip install -r requirements.txt
```

El segundo puede tardar unos minutos.

Este comando crea el archivo de configuración `.env` si no lo tenías. Si ya existe, no lo toca:

```powershell
venv\Scripts\python.exe -c "import pathlib, secrets; archivo = pathlib.Path('.env'); archivo.exists() or archivo.write_text(f'SECRET_KEY={secrets.token_urlsafe(50)}\nDEBUG=False\nALLOWED_HOSTS=127.0.0.1,localhost\nCARPETA_EXTRA_DE_BACKUPS=\n')"
```

## 6. Actualizar la base de datos

```powershell
venv\Scripts\python.exe manage.py migrate
```

Tienen que aparecer líneas que terminan en **OK**, o `No migrations to apply` si ya estaba al día. Si aparece un error en rojo, **no sigas**: sacale una foto y mirá [Volver a la versión anterior](#volver-a-la-versión-anterior).

## 7. Abrir el programa

Hacé doble clic en **`abrir_bar.bat`**, dentro de la carpeta.

- Se abre una ventana negra con dos direcciones, y después el navegador.
- **No cierres la ventana negra** mientras se use el programa: si la cerrás, se corta para todos.
- La primera vez, Windows pregunta por el firewall: tildá **Redes privadas** y tocá **Permitir acceso**.

Para dejarlo en el escritorio: clic derecho en `abrir_bar.bat` → *Enviar a* → *Escritorio (crear acceso directo)*. En Windows 11 puede estar en *Mostrar más opciones*.

Antes de seguir, entrá con tu usuario y fijate que estén tus productos y tus pedidos.

Si en esa compu el programa nunca te pidió usuario y contraseña, todavía no tenés ninguno. Creá el tuyo en PowerShell y después entrá con ese (al escribir la contraseña no se ve nada, es normal):

```powershell
venv\Scripts\python.exe manage.py createsuperuser
```

## 8. Crear los usuarios

Entrá a **Usuarios**, en el menú, y creá uno para cada persona:

| Rol | Qué puede hacer |
|---|---|
| Mozo | Pedidos, mesas, reservas, clientes y cobrar. No ve la cocina |
| Cocina | Solo la pantalla de cocina |
| Cajero | Lo del mozo y la cocina, y además abrir y cerrar la caja y cancelar pedidos |
| Encargado | Todo |

**Importante:** la primera vez que se agregan los roles, los usuarios que ya existían quedan como **encargados**. Revisalos y cambiales el rol.

## 9. Conectar los celulares

1. En la compu, abrí *Configuración* → *Red e Internet* → el wifi del bar → *Propiedades*, y elegí **Red privada**.
2. Conectá el celular al **mismo wifi**. Usá uno solo para el personal, no el de los clientes: los datos, incluidas las contraseñas, viajan sin cifrar por esa red.
3. En el celular, abrí el navegador y escribí la dirección que aparece en la ventana negra, en *En los celulares*. Es parecida a `http://192.168.0.10:8000/`.
4. Cada persona entra con su usuario.

### Instalar la app en los Android

La app abre el programa a pantalla completa, con su ícono. Es la misma para mozos, cocineros, cajeros y encargados. Necesita Android 8 o más nuevo.

El programa y los datos siguen en la compu del bar: la app solo funciona con la compu prendida, la ventana negra abierta y el celular en el wifi del bar.

1. Pasá el archivo `ContraculturaBar.apk`, que está en la carpeta `android`, por WhatsApp, Drive o cable.
2. En el celular, tocá el archivo. Android pide permiso para instalar apps de ese origen: permitilo, volvé atrás y tocá **Instalar**. Si Play Protect avisa que no conoce la app, es porque no viene de Play Store: elegí instalar igual.
3. Abrí **Contracultura Bar**, escribí la dirección de la ventana negra, por ejemplo `192.168.0.10`, y tocá **Conectar**. Queda guardada.
4. Cada persona entra con su usuario. Si Google ofrece guardar la contraseña, en un celular compartido decile que no.

Si la dirección cambia, la app avisa que no pudo conectar y deja escribir la nueva.

Los tickets y las comandas en papel se imprimen desde la compu: la app no imprime.

### En los iPhone

No se puede instalar el APK. Abrí la dirección en Safari y tocá *Compartir* → *Agregar a pantalla de inicio*.

Para la cocina, entrá en la tablet o el celular con un usuario de rol **Cocina**: va directo a su pantalla.

## 10. Dejar la compu lista

- **Que no se suspenda:** *Configuración* → *Sistema* → *Energía* → suspender: **Nunca**, cuando está enchufada.
- **Que no cambie la dirección:** en la configuración del router, reservale una IP fija a la compu. Si no, puede cambiar y hay que volver a escribirla en los celulares.
- **Segunda copia de los backups:** el programa guarda copias en la carpeta `backups`, pero están en la misma compu. Para tener otra afuera, corré `notepad .env`, completá esta línea (si no está, agregala al final) con una carpeta de un pendrive o de la nube, guardá, y cerrá y abrí el programa:

```
CARPETA_EXTRA_DE_BACKUPS=E:/backups-bar
```

- **Pedidos viejos abiertos:** entrá a *Pedidos* y cancelá los que hayan quedado de pruebas. Si no, aparecen siempre primeros en la cocina.

## 11. Probarlo antes de abrir el bar

- [ ] Abrí la caja, si está cerrada.
- [ ] Desde la app en un celular, con un usuario de mozo, abrí un pedido y cargá un producto con una nota.
- [ ] El pedido aparece en la cocina en unos segundos, con la nota.
- [ ] En la cocina tocá **Preparar** y después **Listo**: el pedido sale de la pantalla.
- [ ] Cargá otro producto en ese pedido: vuelve a la cocina solo lo nuevo.
- [ ] Con un usuario de cajero o encargado, cancelá ese pedido de prueba: el stock vuelve solo.
- [ ] En **Backups** figura uno con la fecha de hoy.

---

## Para el uso de todos los días

1. Doble clic en `abrir_bar.bat`.
2. Un cajero o encargado abre la caja.
3. Los productos llegan solos a la cocina apenas el mozo los carga. El botón *Imprimir comanda* es solo para papel.
4. Al cobrar todo el pedido, sale de la cocina.
5. Al terminar, se cierra la caja (se hace un backup solo) y después la ventana negra.

---

## Si algo sale mal

### El celular no entra

Primero fijate que en la compu funcione http://127.0.0.1:8000/. Si ahí anda:

1. Compará la dirección con la de la ventana negra: puede haber cambiado. Cerrá y abrí el programa para ver la nueva.
2. Fijate que el celular esté en el mismo wifi, con los datos móviles apagados y no en la red de invitados.
3. Revisá que el wifi de la compu figure como **Red privada** (paso 9).
4. Revisá el firewall: buscá *Permitir una aplicación a través de Firewall de Windows*, entrá en *Cambiar la configuración* y tildá **Python** en *Privada*. Si no aparece, abrí PowerShell **como administrador** y corré:

```powershell
New-NetFirewallRule -DisplayName "Contracultura Bar" -Direction Inbound -Protocol TCP -LocalPort 8000 -Profile Private -Action Allow
```

### La ventana negra dice "Falta actualizar la base"

Te faltó el paso 6.

### La ventana negra dice "El programa ya esta abierto"

Ya hay otra ventana del programa abierta: usá esa.

### Falta la carpeta venv o Python es viejo

1. Instalá Python desde https://www.python.org/downloads/ y en el instalador tildá **Add python.exe to PATH**.
2. Cerrá PowerShell y volvé a abrirlo como en el paso 2.
3. Si ya había una carpeta `venv`, cambiale el nombre a `venv-vieja`.
4. Corré esto y seguí con la segunda parte del paso 4:

```powershell
py -m venv venv
```

### Hay archivos modificados

Alguien cambió archivos del programa en esa compu. Esto los guarda aparte, sin borrarlos, y no toca tus datos. Después seguí con el paso 5:

```powershell
git stash
```

### Volver a la versión anterior

Con el programa cerrado, y **usando la versión que anotaste** en el paso 3 en lugar de `VERSION`:

```powershell
git switch --detach VERSION
```

```powershell
Move-Item db.sqlite3 db-con-problemas.sqlite3
```

```powershell
Copy-Item db-antes-de-actualizar.sqlite3 db.sqlite3
```

Lo que se haya cargado después de actualizar queda en `db-con-problemas.sqlite3`: no lo borres. El programa se abre como lo abrías antes:

```powershell
venv\Scripts\python.exe manage.py runserver
```

Cuando quieras volver a la versión nueva, corré `git switch main` y repetí desde el paso 3.
