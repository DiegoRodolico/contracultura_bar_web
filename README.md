# 🍺 Contracultura Bar: sistema de gestión

Aplicación web hecha con Django para manejar un bar: pedidos, mesas, stock, clientes y estadísticas de ventas.

## 🚀 Funcionalidades

| Sección | URL | Qué hace |
|---|---|---|
| Dashboard | `/` | Pedidos abiertos, lo facturado hoy, mesas libres y ocupadas, alertas de stock y últimos pedidos |
| Pedidos | `/iniciar_pedido`, `/pedido` | Abrir un pedido (mesa, barra o para llevar) con observaciones, cargar productos con botones por categoría (con precio, stock y promo vigente) y una nota para la cocina, pasarlo por Pendiente → Preparando → Listo, cobrarlo o cancelarlo. Las cantidades se cambian con − y +, la cuenta se puede dividir (partes iguales, por consumo o por monto, cada pago con su medio) y el pedido se puede pasar a otra mesa o juntar con otro |
| Cocina | `/cocina` | Lo que falta preparar, con sus notas; al cobrar un pedido, sale de ahí; se actualiza sola cada 5 segundos |
| Caja | `/caja` | Abrir la caja con el efectivo inicial, cobrar pedidos con su medio de pago (efectivo, débito, crédito, transferencia, QR), registrar ingresos y egresos, y cerrar con arqueo (efectivo esperado contra contado). Sin caja abierta no se puede cobrar |
| Promociones | `/promociones` | Happy hour a precio fijo y 2x1 del mismo producto, por categoría o producto, con días y horario propios (también pasada la medianoche). Se aplican solas según la hora en que se carga el producto (la madrugada cuenta para la noche en que arrancó la promo), y el descuento sale en el pedido y en el ticket |
| Ticket y comanda | botones en cada pedido | Cuenta o ticket para imprimir (o ver y guardar como PDF) y comanda para la cocina con solo lo nuevo de cada vuelta y las observaciones |
| Configuración | `/configuracion` | Datos del ticket (nombre, dirección, teléfono, pie), ancho del papel (58 u 80 mm) y si se imprime solo al cobrar y al mandar a la cocina |
| Usuarios | `/usuarios` | Crear usuarios, elegirles el rol, cambiarles la contraseña o sacarles el acceso. Mozo: pedidos, mesas, reservas, clientes y cobrar; entra directo a Mesas y no ve la cocina. Cocina: solo la pantalla de cocina, a la que entra directo. Cajero: lo del mozo y la cocina, y además maneja la caja y cancela pedidos. Encargado: todo. Los permisos están en `bar_web/roles.py`; una pantalla nueva es solo para el encargado hasta que se agregue ahí |
| Backups | `/backups` | Copia de la base que se hace sola el primer uso de cada día y al cerrar la caja. Se guardan las últimas 60 y también se puede hacer una a mano |
| Mesas | `/mesas` | Plano visual de las mesas con su estado. Al tocar una ocupada se abre su pedido; una libre, un pedido nuevo en esa mesa; una reservada, las reservas |
| Reservas | `/reservas` | Reservas por mesa y horario. La mesa se marca reservada 1 hora antes y la reserva vence si no llegan en 30 minutos |
| Stock crítico | `/stock_critico` | Productos por debajo del stock mínimo, los más urgentes primero |
| Reponer | `/reponer` | Buscar productos, ordenar tocando el título de cada columna, sumar stock y ajustar el mínimo |
| Historial de stock | `/historial_stock` | Cada venta, devolución, reposición, pérdida y ajuste, con filtros y totales |
| Productos | `/producto`, `/categorias` | Alta, edición y activación de productos y categorías, y aumento de precios por porcentaje (todo o una categoría) con vista previa |
| Clientes | `/cliente` | Alta, edición y ficha de cada cliente, con 1 punto por pedido entregado |
| Analytics | `/analytics?dias=30` | Facturación, ganancia (venta menos costo) y margen; ventas por día, hora, categoría y tipo de pedido; productos que más ganancia dejan y los de menor margen; cobros por medio de pago y faltantes o sobrantes de los cierres de caja |
| Admin | `/admin/` | Panel de Django para cargar categorías, productos y mesas |

### Cómo se mueve el stock
- Al **agregar** un producto a un pedido se descuenta del stock. Si no alcanza, el sistema avisa y no lo agrega.
- Al **editar** o **eliminar** un renglón, el stock se ajusta por la diferencia.
- Al **cancelar** un pedido se devuelve todo el stock. Un pedido ya entregado o cancelado no se puede modificar.

### Niveles de stock
- 🔴 **Agotado**: stock = 0
- 🟡 **Crítico**: stock ≤ 50% del mínimo
- 🔵 **Bajo**: entre el 50% del mínimo y el mínimo, inclusive

Se ordenan por diferencia con el mínimo, de mayor a menor (los más críticos primero), y a igual diferencia por nombre.

## 🛠️ Tecnologías
Python 3, Django 6, SQLite, pandas, Bootstrap 5.3.0 y Chart.js 4.6.4. Los archivos de Bootstrap y Chart.js están en `static/vendor`, así que la app funciona sin internet.

## ⚙️ Instalación

Hace falta Python 3.12 o más nuevo y git.

### Windows

1. Instalá Python desde https://www.python.org/downloads/ y en el instalador tildá **"Add python.exe to PATH"**.
2. Instalá git desde https://git-scm.com/download/win.
3. Abrí **PowerShell** en la carpeta donde quieras dejar el programa y corré:

```powershell
git clone https://github.com/DiegoRodolico/contracultura_bar_web.git
cd contracultura_bar_web

py -m venv venv
venv\Scripts\activate
pip install -r requirements.txt

copy .env.example .env
py -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

py manage.py migrate
py manage.py createsuperuser
```

Si al activar el venv PowerShell dice que *la ejecución de scripts está deshabilitada*, corré una sola vez `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` y volvé a probar. Para editar el `.env` alcanza con el Bloc de notas: `notepad .env`.

Cada vez que quieras usar el programa, hacé doble clic en **`abrir_bar.bat`**. Se abre una ventana negra con las direcciones para entrar y después el navegador. No cierres esa ventana mientras se use: cerrarla apaga el programa. Para tenerlo a mano, clic derecho en el archivo → *Enviar a* → *Escritorio (crear acceso directo)*.

### Linux

```bash
git clone https://github.com/DiegoRodolico/contracultura_bar_web.git
cd contracultura_bar_web

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

### Después de instalar

La clave que imprime el comando `get_random_secret_key` va en `SECRET_KEY` dentro de `.env`. Ese archivo no se sube a git: guarda la clave secreta, `DEBUG` y `ALLOWED_HOSTS` (los dominios o IPs desde donde se entra, separados por coma). En un servidor real poné `DEBUG=False`.

Después abrí http://127.0.0.1:8000/ en el navegador y entrá con el usuario que creaste. Todas las páginas piden usuario y contraseña. Para sumar usuarios, crealos desde `/usuarios`.

### Usarlo desde los celulares

1. Conectá la notebook y los celulares al mismo wifi. Usá uno **solo para el personal**, no el de los clientes: los datos viajan sin cifrar por esa red.
2. En Windows, en las propiedades de ese wifi, elegí el perfil **Red privada**.
3. Abrí el programa con `abrir_bar.bat` (en Linux, `venv/bin/python abrir_bar.py`). La primera vez, Windows pregunta por el firewall: permití el acceso **solo en redes privadas**.
4. En el celular, abrí en el navegador la dirección que aparece en la ventana, por ejemplo `http://192.168.0.10:8000/`. El encargado también la ve en `/usuarios`.
5. Cada persona entra con su propio usuario. Para tenerlo como ícono, usá *Agregar a la pantalla de inicio* en el menú del navegador.

Si no entra:

- **Cambió la dirección.** El router puede darle otra a la notebook. Cerrá y abrí el programa para ver la nueva; para que no cambie más, reservale una IP fija a la notebook en la configuración del router.
- **La notebook se suspendió.** En *Configuración → Sistema → Energía*, poné que nunca se suspenda mientras está enchufada.
- **El celular está usando los datos móviles** o el wifi de invitados, que suele no dejar ver otros equipos.
- **El firewall bloquea el programa.** En *Permitir una aplicación a través de Firewall de Windows*, tildá Python en redes privadas.

### Pantallas para celular

Desde un celular, Mesas, Pedidos, Reservas, Clientes y el pedido usan las plantillas de `bar_web/templates/celular/` y los archivos de `static/celular/`. Las demás pantallas son las de siempre, con la barra de abajo. Al cambiar un archivo de `static/celular/`, subí el número `?v=` donde se lo incluye para que los celulares bajen la versión nueva.

### App para Android

`android/ContraculturaBar.apk` abre el programa a pantalla completa desde el celular. Los pasos para instalarla están en [ACTUALIZAR_COMPU_DEL_BAR.md](ACTUALIZAR_COMPU_DEL_BAR.md#instalar-la-app-en-los-android).

Para volver a armarla hacen falta Java 17, las build-tools y la plataforma 34 de Android, y la clave de firma, que no está en el repositorio. Antes, subí `VERSION` en `android/armar_apk.sh`:

```bash
HERRAMIENTAS=/ruta/build-tools PLATAFORMA=/ruta/android.jar android/armar_apk.sh
```

### Actualizar una instalación que ya existe

Para la compu del bar, con Windows, seguí la guía paso a paso: [ACTUALIZAR_COMPU_DEL_BAR.md](ACTUALIZAR_COMPU_DEL_BAR.md).

Antes, cerrá la ventana del programa.

Con el venv activado, en la carpeta del programa:

```powershell
git pull
pip install -r requirements.txt
py manage.py migrate
```

En Linux, cambiá `py` por `python`. Si la instalación es anterior al `.env`, primero crealo como en la instalación (copiá `.env.example` a `.env` y poné una clave nueva): sin ese archivo el programa no arranca. La base de datos (`db.sqlite3`) no se toca con `git pull`, pero conviene copiarla antes de un `migrate`.

### Backups

Se guardan solos en la carpeta `backups`, que no se sube a git. Para tener además una copia fuera de la máquina, poné en `.env` una carpeta de un pendrive o de la nube (OneDrive, Google Drive) y reiniciá el programa:

```
CARPETA_EXTRA_DE_BACKUPS=E:/backups-bar
```

En las dos carpetas quedan los últimos 60 y los más viejos se borran solos. Si no se puede hacer una copia, el programa avisa en pantalla.

Para volver a un backup:

1. Cerrá el programa.
2. Cambiale el nombre a `db.sqlite3` (por ejemplo, `db-anterior.sqlite3`), por si lo necesitás.
3. Copiá el backup elegido de `backups` a la carpeta del programa y ponele `db.sqlite3`.
4. Corré `py manage.py migrate` y abrí el programa.

### Cuando llegue la impresora de tickets

1. Instalá la impresora en Windows con su driver y ponela como **impresora predeterminada**.
2. En `/configuracion` elegí el ancho del papel y tildá *Imprimir el ticket automáticamente al cobrar* y, si querés, también la comanda.
3. Para que imprima directo, sin el cuadro de diálogo de impresión, abrí el programa con un acceso directo de Chrome que tenga esto en *Destino*:

```
"C:\Program Files\Google\Chrome\Application\chrome.exe" --kiosk-printing http://127.0.0.1:8000/
```

Mientras no haya impresora, dejá esas opciones apagadas: el ticket y la comanda se pueden ver igual y, desde el botón Imprimir, guardar como PDF.

### Datos de prueba
La base arranca vacía. Para cargar productos de ejemplo, con distintos niveles de stock:

```bash
python manage.py seed_stock          # agregá --reset para borrar y volver a cargar
```

No lo corras en la base del bar: si ya hay productos con esos nombres, les pisa el precio, el costo y el stock. `--reset` no borra productos con ventas o movimientos, ni categorías que tengan otros productos.

También se pueden cargar categorías, productos y mesas a mano desde `/admin`.

## ✅ Tests

```bash
python manage.py test bar_web
```

## 📋 Estado y pendientes

---
📄 Uso libre para aprendizaje y desarrollo personal.
