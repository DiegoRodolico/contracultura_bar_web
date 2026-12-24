import pandas as pd
from django.db.models import F, Q, Sum
from django.utils import timezone
from datetime import datetime, time, timedelta

from .models import Cajas, DetallePedido, EstadoCaja, MedioDePago, MovimientosCaja, TipoMovimientoCaja


def primer_dia_del_periodo(dias):
    return timezone.localdate() - timedelta(days=dias - 1)


def inicio_del_periodo(dias):
    return timezone.make_aware(datetime.combine(primer_dia_del_periodo(dias), time.min))


def obtener_dataframe_ventas(dias=30):
    desde = inicio_del_periodo(dias)

    qs = DetallePedido.objects.filter(
        pedido__estado='ENTREGADO',
        pedido__fecha_creacion__gte=desde,
    ).values(
        'cantidad',
        'subtotal',
        'costo_unitario',
        'producto__nombre',
        'producto__categoria__nombre',
        'pedido__id',
        'pedido__tipo',
        'pedido__fecha_creacion',
        'pedido__total',
    )

    df = pd.DataFrame.from_records(qs)
    if df.empty:
        return df

    df = df.rename(columns={
        'producto__nombre': 'producto',
        'producto__categoria__nombre': 'categoria',
        'pedido__id': 'pedido_id',
        'pedido__tipo': 'tipo_pedido',
        'pedido__fecha_creacion': 'fecha',
        'pedido__total': 'total_pedido',
    })

    df['fecha'] = pd.to_datetime(df['fecha'], utc=True).dt.tz_convert(timezone.get_current_timezone_name())
    df['dia'] = df['fecha'].dt.date
    df['hora'] = df['fecha'].dt.hour
    df['dia_semana'] = df['fecha'].dt.day_name()
    df['categoria'] = df['categoria'].fillna('Sin categoría')
    df['subtotal'] = df['subtotal'].astype(float)
    df['costo'] = df['cantidad'] * df['costo_unitario'].astype(float)
    df['ganancia'] = df['subtotal'] - df['costo']

    return df


def ventas_por_dia(df, dias):
    todos_los_dias = [primer_dia_del_periodo(dias) + timedelta(days=numero) for numero in range(dias)]
    tabla = df.groupby('dia')[['subtotal', 'ganancia']].sum().reindex(todos_los_dias, fill_value=0)
    return {
        'labels': [d.strftime('%d/%m') for d in tabla.index],
        'valores': [round(v, 2) for v in tabla['subtotal']],
        'ganancias': [round(v, 2) for v in tabla['ganancia']],
    }


def ganancia_por_producto(df):
    tabla = df.groupby('producto').agg(
        unidades=('cantidad', 'sum'),
        facturacion=('subtotal', 'sum'),
        costo=('costo', 'sum'),
        ganancia=('ganancia', 'sum'),
    )
    tabla['margen'] = (tabla['ganancia'] / tabla['facturacion'].replace(0, float('nan')) * 100).fillna(0)
    return tabla.sort_values('ganancia', ascending=False).round(1).reset_index().to_dict('records')


def ventas_por_medio_de_pago(dias):
    desde = inicio_del_periodo(dias)
    totales = dict(
        MovimientosCaja.objects.filter(tipo=TipoMovimientoCaja.VENTA, fecha_movimiento__gte=desde)
        .order_by().values_list('medio_de_pago').annotate(total=Sum('monto'))
    )
    medios_usados = [(medio, etiqueta) for medio, etiqueta in MedioDePago.choices if medio in totales]
    return {
        'labels': [etiqueta for medio, etiqueta in medios_usados],
        'valores': [float(totales[medio]) for medio, etiqueta in medios_usados],
    }


def resumen_de_cajas(dias):
    desde = inicio_del_periodo(dias)
    cajas_cerradas = Cajas.objects.filter(estado=EstadoCaja.CERRADA, fecha_cierre__gte=desde).annotate(
        diferencia_de_arqueo=F('monto_final') - F('efectivo_esperado'),
    )
    totales = cajas_cerradas.aggregate(
        faltantes=Sum('diferencia_de_arqueo', filter=Q(diferencia_de_arqueo__lt=0)),
        sobrantes=Sum('diferencia_de_arqueo', filter=Q(diferencia_de_arqueo__gt=0)),
    )
    return {
        'cantidad': cajas_cerradas.count(),
        'faltantes': totales['faltantes'] or 0,
        'sobrantes': totales['sobrantes'] or 0,
        'ultimas': cajas_cerradas.order_by('-fecha_cierre')[:8],
    }


def top_productos(df, n=10):
    serie = df.groupby('producto')['cantidad'].sum().sort_values(ascending=False).head(n)
    return {
        'labels': list(serie.index),
        'valores': [int(v) for v in serie.values],
    }


def ventas_por_categoria(df):
    serie = df.groupby('categoria')['subtotal'].sum().sort_values(ascending=False)
    return {
        'labels': list(serie.index),
        'valores': [round(v, 2) for v in serie.values],
    }


def ventas_por_hora(df):
    serie = df.groupby('hora')['subtotal'].sum().reindex(range(24), fill_value=0)
    return {
        'labels': [f'{h}:00' for h in serie.index],
        'valores': [round(v, 2) for v in serie.values],
    }


def ventas_por_tipo(df):
    serie = df.groupby('tipo_pedido')['subtotal'].sum().sort_values(ascending=False)
    return {
        'labels': list(serie.index),
        'valores': [round(v, 2) for v in serie.values],
    }


def resumen_general(df, dias):
    pedidos_unicos = df['pedido_id'].nunique() if not df.empty else 0
    facturacion_total = df['subtotal'].sum() if not df.empty else 0
    ganancia_total = df['ganancia'].sum() if not df.empty else 0
    ticket_promedio = (facturacion_total / pedidos_unicos) if pedidos_unicos else 0
    margen = (ganancia_total / facturacion_total * 100) if facturacion_total else 0

    return {
        'dias_analizados': dias,
        'pedidos_totales': pedidos_unicos,
        'facturacion_total': round(facturacion_total, 2),
        'ganancia_total': round(ganancia_total, 2),
        'margen': round(margen, 1),
        'ticket_promedio': round(ticket_promedio, 2),
        'producto_estrella': df.groupby('producto')['cantidad'].sum().idxmax() if not df.empty else '—',
    }