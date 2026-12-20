# 🍺 Contracultura Bar: sistema de gestión

Aplicación web hecha con Django para manejar un bar: pedidos, mesas, stock, clientes y estadísticas de ventas.

## 🚀 Funcionalidades

| Sección | URL | Qué hace |
|---|---|---|
| Dashboard | `/` | Pedidos abiertos, lo facturado hoy, mesas libres y ocupadas, alertas de stock y últimos pedidos |
| Pedidos | `/iniciar_pedido`, `/pedido` | Abrir un pedido (mesa, barra o para llevar), cargar productos, cerrarlo o cancelarlo. Pedidos activos e historial |
| Mesas | `/mesas` | Plano visual de las mesas con su estado (libre, ocupada o reservada) |
| Stock crítico | `/stock_critico` | Productos por debajo del stock mínimo, los más urgentes primero |
| Reponer | `/reponer` | Buscar productos, sumar stock y ajustar el mínimo |
| Carta | `/producto` | Productos agrupados por categoría |
| Clientes | `/cliente` | Alta, edición y baja de clientes |
| Analytics | `/analytics?dias=30` | Ventas por día, hora, categoría y tipo de pedido; productos más vendidos y ticket promedio |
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
Python 3, Django 6, SQLite, pandas, Bootstrap 5 y Chart.js.

## ⚙️ Instalación (Linux)

```bash
git clone https://github.com/DiegoRodolico/contracultura_bar_web.git
cd contracultura_bar_web

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py createsuperuser   # opcional, para entrar a /admin
python manage.py runserver
```

Después abrí http://127.0.0.1:8000/ en el navegador.

### Datos de prueba
La base arranca vacía. Para cargar productos de ejemplo, con distintos niveles de stock:

```bash
python manage.py seed_stock          # agregá --reset para borrar y volver a cargar
```

También se pueden cargar categorías, productos y mesas a mano desde `/admin`.

## ✅ Tests

```bash
python manage.py test bar_web
```

## 📋 Estado y pendientes
- Los modelos `Cajas`, `MovimientosCaja` y `MovimientosInventario` están definidos pero todavía no tienen pantallas.
- No hay login: cualquiera con acceso a la URL puede usar el sistema. Está pensado para uso local.
- `DEBUG = True` y la `SECRET_KEY` están en el código: sirven para desarrollo, no para producción.

---
📄 Uso libre para aprendizaje y desarrollo personal.
