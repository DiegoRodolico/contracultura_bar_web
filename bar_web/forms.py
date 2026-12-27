from datetime import datetime
from decimal import Decimal

from django import forms
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q, TextChoices
from django.utils import timezone
from .models import (
    Categorias, Clientes, DetallePedido, EstadoReserva, IconosCategoria, Pedidos, Mesas, Productos,
    Reservas, TipoMovimiento, MedioDePago, TipoMovimientoCaja, Configuracion, Promocion, TipoPromocion,
    DiaDeLaSemana, EstadoMesa, ESTADOS_ABIERTOS, Perfil, Rol,
)


MAXIMO_DE_UNIDADES = 100000

AYUDA_DEL_ROL = (
    'Mozo: pedidos, mesas, reservas y cobrar. '
    'Cocina: solo la pantalla de cocina. '
    'Cajero: lo del mozo y la cocina, y también maneja la caja y cancela pedidos. '
    'Encargado: puede hacer todo.'
)


class usuarioNuevoForm(UserCreationForm):
    rol = forms.ChoiceField(choices=Rol.choices, help_text=AYUDA_DEL_ROL)

    class Meta:
        model = User
        fields = ['username', 'first_name']
        labels = {'username': 'Usuario para entrar', 'first_name': 'Nombre'}
        help_texts = {'username': 'Sin espacios. Ej: caro'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo in self.fields.values():
            campo.widget.attrs['class'] = 'form-control'
        self.fields['rol'].widget.attrs['class'] = 'form-select'

    def save(self, commit=True):
        usuario = super().save(commit)
        Perfil.asignar(usuario, self.cleaned_data['rol'])
        return usuario


class usuarioEditarForm(forms.ModelForm):
    rol = forms.ChoiceField(choices=Rol.choices, help_text=AYUDA_DEL_ROL, widget=forms.Select(attrs={'class': 'form-select'}))

    class Meta:
        model = User
        fields = ['username', 'first_name', 'rol', 'is_active']
        labels = {'username': 'Usuario para entrar', 'first_name': 'Nombre', 'is_active': 'Puede entrar a la app'}
        help_texts = {'username': '', 'is_active': 'Destildalo si ya no trabaja acá: se conserva todo lo que hizo.'}
        widgets = {
            'username': forms.TextInput(attrs={'class': 'form-control'}),
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['rol'].initial = Perfil.rol_de(self.instance)

    def save(self, commit=True):
        usuario = super().save(commit)
        Perfil.asignar(usuario, self.cleaned_data['rol'])
        return usuario


class claveForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo in self.fields.values():
            campo.widget.attrs['class'] = 'form-control'


class formularioDeCambios(forms.ModelForm):
    def guardar_cambios(self):
        self.instance.save(update_fields=self.changed_data)


class clienteForm(formularioDeCambios):
    class Meta:
        model = Clientes
        fields = ['nombre', 'telefono']
        widgets = {
            'nombre': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Ej: Juan Pérez',
                'autofocus': True,
            }),
            'telefono': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Ej: 11 2345-6789',
            }),
        }
        labels = {
            'nombre': 'Nombre completo',
            'telefono': 'Teléfono',
        }

    def clean_nombre(self):
        nombre = self.cleaned_data['nombre'].strip()
        if not nombre:
            raise forms.ValidationError('El nombre no puede estar vacío.')
        return nombre


class iniciarPedidoForm(forms.ModelForm):
    class Meta:
        model = Pedidos
        fields = ['tipo', 'mesa', 'cliente', 'observaciones']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['mesa'].queryset = Mesas.objects.all()
        self.fields['mesa'].required = False
        self.fields['cliente'].required = False
        self.fields['cliente'].queryset = Clientes.objects.order_by('nombre')
        self.fields['cliente'].empty_label = '— Sin cliente —'

    @transaction.atomic
    def abrir_pedido(self, usuario):
        if self.instance.mesa:
            self.instance.mesa.ocupar_si_esta_libre()
        self.instance.abierto_por = usuario
        return self.save()

    def clean_mesa(self):
        mesa = self.cleaned_data.get('mesa')
        tipo = self.cleaned_data.get('tipo')
        if tipo == 'MESA' and mesa is None:
            raise forms.ValidationError('Para un pedido de tipo MESA tenés que elegir una mesa.')
        if tipo != 'MESA':
            return None
        if mesa and mesa.estado != 'LIBRE':
            raise forms.ValidationError(f'La mesa {mesa.numero} no está libre ({mesa.get_estado_display()}).')
        return mesa

class observacionesPedidoForm(forms.ModelForm):
    class Meta:
        model = Pedidos
        fields = ['observaciones']
        widgets = {
            'observaciones': forms.Textarea(attrs={
                'class': 'form-control', 'rows': 2,
                'placeholder': 'Ej: sin cebolla, la burger bien cocida, traer todo junto',
            }),
        }


class pedidoForm(forms.ModelForm):
    class Meta:
        model = DetallePedido
        fields = ['producto', 'cantidad', 'nota']
        widgets = {
            'nota': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nota (opcional). Ej: sin cebolla', 'maxlength': '100', 'autocomplete': 'off'}),
            'producto': forms.Select(attrs={'class': 'form-select'}),
            'cantidad': forms.NumberInput(attrs={'class': 'form-control', 'min': '1'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['producto'].queryset = Productos.objects.filter(activo=True).order_by('nombre')
        self.fields['producto'].empty_label = 'Elegí un producto'
        self.fields['producto'].required = True
        self.fields['cantidad'].initial = 1

    def clean_cantidad(self):
        cantidad = self.cleaned_data['cantidad']
        if cantidad <= 0:
            raise forms.ValidationError('La cantidad debe ser mayor a 0.')
        return cantidad

class editarDetalleForm(forms.ModelForm):
    class Meta:
        model = DetallePedido
        fields = ['cantidad', 'nota']
        labels = {'nota': 'Nota para la cocina'}
        widgets = {
            'nota': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Ej: 1 sin cebolla'}),
            'cantidad': forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'autofocus': True}),
        }

    def clean_cantidad(self):
        cantidad = self.cleaned_data['cantidad']
        if cantidad <= 0:
            raise forms.ValidationError('La cantidad debe ser mayor a 0.')
        return cantidad


class reponerStockForm(forms.Form):
    cantidad = forms.IntegerField(
        min_value=1,
        max_value=MAXIMO_DE_UNIDADES,
        label='Cantidad a reponer',
        help_text='Se sumará al stock actual.',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'autofocus': True}),
    )
    motivo = forms.CharField(
        required=False,
        max_length=200,
        label='Detalle (opcional)',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: compra al proveedor'}),
    )
    nuevo_stock_minimo = forms.IntegerField(
        required=False,
        min_value=0,
        max_value=MAXIMO_DE_UNIDADES,
        label='Nuevo stock mínimo (opcional)',
        help_text='Dejar vacío para no modificarlo.',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
    )

    def clean_cantidad(self):
        cantidad = self.cleaned_data['cantidad']
        if cantidad <= 0:
            raise forms.ValidationError('La cantidad debe ser mayor a 0.')
        return cantidad

class productoForm(formularioDeCambios):
    class Meta:
        model = Productos
        fields = ['nombre', 'categoria', 'precio', 'costo', 'stock', 'stock_minimo', 'descripcion', 'activo']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'autofocus': True}),
            'categoria': forms.Select(attrs={'class': 'form-select'}),
            'precio': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'}),
            'costo': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'}),
            'stock': forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
            'stock_minimo': forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'activo': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
        labels = {
            'precio': 'Precio de venta ($)',
            'costo': 'Costo ($)',
            'stock': 'Stock inicial',
            'stock_minimo': 'Stock mínimo',
            'descripcion': 'Descripción',
        }
        help_texts = {
            'stock_minimo': 'Por debajo de este número el producto aparece en las alertas.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['categoria'].queryset = Categorias.objects.order_by('nombre')
        self.fields['categoria'].empty_label = 'Sin categoría'
        self.fields['stock_minimo'].required = True

        producto_ya_existe = self.instance.pk is not None
        if producto_ya_existe:
            del self.fields['stock']
        else:
            self.fields['stock'].required = True

    def clean_nombre(self):
        nombre = self.cleaned_data['nombre'].strip()
        if not nombre:
            raise forms.ValidationError('El nombre no puede estar vacío.')

        repetido = Productos.objects.filter(nombre__iexact=nombre).exclude(id=self.instance.id)
        if repetido.exists():
            raise forms.ValidationError('Ya existe un producto con ese nombre.')
        return nombre

    def clean_precio(self):
        precio = self.cleaned_data['precio']
        if precio < 0:
            raise forms.ValidationError('No puede ser negativo.')
        return precio

    def clean_costo(self):
        costo = self.cleaned_data['costo']
        if costo < 0:
            raise forms.ValidationError('No puede ser negativo.')
        return costo

    def clean_stock(self):
        stock = self.cleaned_data['stock']
        if stock < 0:
            raise forms.ValidationError('No puede ser negativo.')
        return stock

    def clean_stock_minimo(self):
        stock_minimo = self.cleaned_data['stock_minimo']
        if stock_minimo < 0:
            raise forms.ValidationError('No puede ser negativo.')
        return stock_minimo


class categoriaForm(forms.ModelForm):
    class Meta:
        model = Categorias
        fields = ['nombre', 'icono', 'descripcion']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'autofocus': True}),
            'icono': forms.Select(attrs={'class': 'form-select'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }
        labels = {'descripcion': 'Descripción', 'icono': 'Ícono'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        opciones = []
        for emoji, nombre in IconosCategoria.choices:
            opciones.append((emoji, f'{emoji}  {nombre}'))
        self.fields['icono'].choices = opciones

    def clean_nombre(self):
        nombre = self.cleaned_data['nombre'].strip()
        if not nombre:
            raise forms.ValidationError('El nombre no puede estar vacío.')

        repetida = Categorias.objects.filter(nombre__iexact=nombre).exclude(id=self.instance.id)
        if repetida.exists():
            raise forms.ValidationError('Ya existe una categoría con ese nombre.')
        return nombre


class ajusteStockForm(forms.Form):
    TIPOS = [
        (TipoMovimiento.PERDIDA, 'Pérdida (rotura, vencido, consumo interno)'),
        (TipoMovimiento.AJUSTE, 'Conteo físico (dejar el stock en lo que realmente hay)'),
    ]

    tipo = forms.ChoiceField(
        choices=TIPOS,
        label='Tipo de ajuste',
        widget=forms.RadioSelect(attrs={'class': 'form-check-input'}),
    )
    cantidad = forms.IntegerField(
        min_value=0,
        max_value=MAXIMO_DE_UNIDADES,
        label='Cantidad',
        help_text='Pérdida: unidades perdidas. Conteo físico: unidades que contaste.',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
    )
    motivo = forms.CharField(
        max_length=200,
        label='Motivo',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: se rompieron 2 botellas'}),
    )

    def clean(self):
        datos = super().clean()
        if datos.get('tipo') == TipoMovimiento.PERDIDA and datos.get('cantidad') == 0:
            self.add_error('cantidad', 'Poné cuántas unidades se perdieron.')
        return datos


class filtroHistorialForm(forms.Form):
    producto = forms.ModelChoiceField(
        queryset=Productos.objects.order_by('nombre'),
        required=False,
        empty_label='Todos los productos',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    tipo = forms.ChoiceField(
        choices=[('', 'Todos los tipos')] + TipoMovimiento.choices,
        required=False,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    dias = forms.IntegerField(
        min_value=1,
        max_value=365,
        required=False,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'max': '365'}),
    )


class reservaForm(forms.ModelForm):
    class Meta:
        model = Reservas
        fields = ['mesa', 'fecha_hora', 'nombre', 'telefono', 'personas', 'observaciones']
        widgets = {
            'mesa': forms.Select(attrs={'class': 'form-select'}),
            'fecha_hora': forms.DateTimeInput(
                attrs={'class': 'form-control', 'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M',
            ),
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Juan Pérez'}),
            'telefono': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 11 2345-6789'}),
            'personas': forms.NumberInput(attrs={'class': 'form-control', 'min': '1'}),
            'observaciones': forms.Textarea(attrs={'class': 'form-control', 'rows': 2,
                                                   'placeholder': 'Ej: cumpleaños, silla para bebé'}),
        }
        labels = {
            'fecha_hora': 'Fecha y hora',
            'nombre': 'A nombre de',
            'telefono': 'Teléfono',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['mesa'].queryset = Mesas.objects.order_by('numero')
        self.fields['mesa'].empty_label = 'Elegí la mesa'

    def clean_fecha_hora(self):
        fecha_hora = self.cleaned_data['fecha_hora']
        if fecha_hora < timezone.now() - Reservas.TOLERANCIA:
            raise forms.ValidationError('La fecha y hora ya pasó.')
        return fecha_hora

    def clean_personas(self):
        personas = self.cleaned_data['personas']
        if personas < 1:
            raise forms.ValidationError('Tiene que ser al menos 1 persona.')
        return personas

    def clean(self):
        datos = super().clean()
        mesa = datos.get('mesa')
        fecha_hora = datos.get('fecha_hora')
        personas = datos.get('personas')

        if mesa and personas and mesa.capacidad and personas > mesa.capacidad:
            self.add_error('personas', f'La mesa {mesa.numero} es para {mesa.capacidad} personas.')

        if mesa and fecha_hora:
            superpuesta = Reservas.objects.filter(
                mesa=mesa,
                estado=EstadoReserva.ACTIVA,
                fecha_hora__gt=fecha_hora - Reservas.DURACION,
                fecha_hora__lt=fecha_hora + Reservas.DURACION,
            ).exclude(id=self.instance.id).first()
            if superpuesta:
                self.add_error('fecha_hora', f'La mesa {mesa.numero} ya está reservada a las '
                                             f'{timezone.localtime(superpuesta.fecha_hora):%H:%M} ({superpuesta.nombre}).')
        return datos


class aperturaCajaForm(forms.Form):
    monto_inicial = forms.DecimalField(
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label='Efectivo inicial',
        help_text='La plata que hay en la caja al arrancar el turno (el cambio).',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'autofocus': True}),
    )


class FormaDeCobro(TextChoices):
    TODO = 'TODO', 'Todo junto'
    PARTES = 'PARTES', 'Partes iguales'
    CONSUMO = 'CONSUMO', 'Lo que consumió'
    MONTO = 'MONTO', 'Otro monto'


class cobroForm(forms.Form):
    medio_de_pago = forms.ChoiceField(
        choices=MedioDePago.choices,
        label='Medio de pago',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    forma = forms.ChoiceField(choices=FormaDeCobro.choices, required=False)
    personas = forms.IntegerField(
        min_value=1,
        max_value=100,
        required=False,
        label='¿Cuántas personas faltan pagar?',
        widget=forms.NumberInput(attrs={'class': 'form-control'}),
    )
    monto = forms.DecimalField(
        min_value=Decimal('0.01'),
        max_digits=10,
        decimal_places=2,
        required=False,
        label='Monto',
        widget=forms.NumberInput(attrs={'class': 'form-control'}),
    )
    falta_en_pantalla = forms.DecimalField(required=False, widget=forms.HiddenInput())

    CAMPO_OBLIGATORIO = {
        FormaDeCobro.PARTES: 'personas',
        FormaDeCobro.MONTO: 'monto',
    }

    def __init__(self, *args, pedido, **kwargs):
        super().__init__(*args, **kwargs)
        self.detalles = [detalle for detalle in pedido.detallepedido_set.select_related('producto') if detalle.cantidad_sin_pagar]
        for detalle in self.detalles:
            self.fields[f'unidades_{detalle.id}'] = forms.IntegerField(
                min_value=0,
                max_value=detalle.cantidad_sin_pagar,
                required=False,
                initial=0,
                label=detalle.producto.nombre,
                widget=forms.NumberInput(attrs={
                    'class': 'form-control unidades-a-pagar',
                    'aria-label': f'Unidades de {detalle.producto.nombre} que paga',
                    'data-subtotal': str(detalle.subtotal),
                    'data-cantidad': detalle.cantidad,
                    'data-pagadas': detalle.cantidad_pagada,
                }),
            )

    @property
    def productos_sin_pagar(self):
        return [(detalle, self[f'unidades_{detalle.id}']) for detalle in self.detalles]

    @property
    def unidades_por_detalle(self):
        unidades_elegidas = {detalle.id: self.cleaned_data.get(f'unidades_{detalle.id}') for detalle in self.detalles}
        return {detalle_id: unidades for detalle_id, unidades in unidades_elegidas.items() if unidades}

    def clean_forma(self):
        return self.cleaned_data['forma'] or FormaDeCobro.TODO

    def clean(self):
        datos = super().clean()
        campo_obligatorio = self.CAMPO_OBLIGATORIO.get(datos.get('forma'))
        if campo_obligatorio and not self.errors and datos.get(campo_obligatorio) is None:
            self.add_error(campo_obligatorio, 'Completá este dato para cobrar.')
        if datos.get('forma') == FormaDeCobro.CONSUMO and not self.errors and not self.unidades_por_detalle:
            raise forms.ValidationError('Elegí qué productos paga.')
        return datos

    @property
    def primer_error(self):
        return next(iter(self.errors.values()))[0]


class aumentoDePreciosForm(forms.Form):
    REDONDEOS = [(10, '$10'), (50, '$50'), (100, '$100'), (500, '$500'), (1, '$1')]

    categoria = forms.ModelChoiceField(
        queryset=Categorias.objects.order_by('nombre'),
        required=False,
        label='Categoría',
        empty_label='Todas las categorías',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    porcentaje = forms.DecimalField(
        min_value=Decimal('0.1'),
        max_value=500,
        decimal_places=2,
        label='Aumento (%)',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 10'}),
    )
    redondeo = forms.TypedChoiceField(
        choices=REDONDEOS,
        coerce=int,
        initial=100,
        label='Redondear para arriba a múltiplos de',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )


class cambioDeMesaForm(forms.Form):
    mesa = forms.ModelChoiceField(
        queryset=Mesas.objects.filter(estado=EstadoMesa.LIBRE).order_by('numero'),
        label='Pasar a una mesa libre',
        empty_label='Elegí la mesa',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )


class opcionDePedido(forms.ModelChoiceField):
    def label_from_instance(self, pedido):
        lugar = f'Mesa {pedido.mesa.numero}' if pedido.mesa else pedido.get_tipo_display()
        return f'{lugar} — pedido #{pedido.id}'


class juntarPedidosForm(forms.Form):
    pedido_destino = opcionDePedido(
        queryset=Pedidos.objects.none(),
        label='Juntar con otro pedido',
        empty_label='Elegí el pedido',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )

    def __init__(self, *args, pedido, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['pedido_destino'].queryset = Pedidos.objects.filter(
            estado__in=ESTADOS_ABIERTOS,
        ).exclude(id=pedido.id).select_related('mesa').order_by('mesa__numero', 'id')


class movimientoCajaForm(forms.Form):
    TIPOS = [
        (TipoMovimientoCaja.INGRESO, 'Ingreso (entra plata)'),
        (TipoMovimientoCaja.EGRESO, 'Egreso (sale plata)'),
    ]

    tipo = forms.ChoiceField(
        choices=TIPOS,
        label='Tipo',
        widget=forms.RadioSelect(attrs={'class': 'form-check-input'}),
    )
    monto = forms.DecimalField(
        min_value=Decimal('0.01'),
        max_digits=10,
        decimal_places=2,
        label='Monto',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0.01', 'step': '0.01'}),
    )
    medio_de_pago = forms.ChoiceField(
        choices=MedioDePago.choices,
        label='Medio de pago',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    descripcion = forms.CharField(
        max_length=200,
        label='Descripción',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: pago al proveedor de hielo'}),
    )


class cierreCajaForm(forms.Form):
    efectivo_contado = forms.DecimalField(
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label='Efectivo contado',
        help_text='Contá la plata que hay en la caja y anotala acá.',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'}),
    )
    observaciones = forms.CharField(
        required=False,
        label='Observaciones',
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Ej: faltan $500, se dio mal un vuelto'}),
    )


class configuracionForm(forms.ModelForm):
    class Meta:
        model = Configuracion
        fields = [
            'nombre_del_bar', 'direccion', 'telefono', 'pie_del_ticket', 'ancho_del_papel',
            'imprimir_ticket_al_cobrar', 'imprimir_comanda_al_enviar',
        ]
        labels = {
            'nombre_del_bar': 'Nombre del bar',
            'direccion': 'Dirección',
            'telefono': 'Teléfono',
            'pie_del_ticket': 'Texto al pie del ticket',
            'ancho_del_papel': 'Ancho del papel de la impresora',
            'imprimir_ticket_al_cobrar': 'Imprimir el ticket automáticamente al cobrar',
            'imprimir_comanda_al_enviar': 'Imprimir la comanda automáticamente al mandarla a la cocina',
        }
        help_texts = {
            'imprimir_ticket_al_cobrar': 'Dejalo apagado mientras no haya impresora: el ticket se puede ver y guardar como PDF igual.',
            'imprimir_comanda_al_enviar': 'Lo mismo para la comanda de la cocina.',
        }
        widgets = {
            'nombre_del_bar': forms.TextInput(attrs={'class': 'form-control'}),
            'direccion': forms.TextInput(attrs={'class': 'form-control'}),
            'telefono': forms.TextInput(attrs={'class': 'form-control'}),
            'pie_del_ticket': forms.TextInput(attrs={'class': 'form-control'}),
            'ancho_del_papel': forms.Select(attrs={'class': 'form-select'}),
            'imprimir_ticket_al_cobrar': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'imprimir_comanda_al_enviar': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


HORARIOS_CADA_15_MINUTOS = [
    (f'{hora:02d}:{minutos:02d}', f'{hora:02d}:{minutos:02d}') for hora in range(24) for minutos in (0, 15, 30, 45)
]


def texto_a_hora(texto):
    return datetime.strptime(texto, '%H:%M').time()


class promocionForm(forms.ModelForm):
    hora_desde = forms.TypedChoiceField(
        choices=HORARIOS_CADA_15_MINUTOS,
        coerce=texto_a_hora,
        label='Desde las',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    hora_hasta = forms.TypedChoiceField(
        choices=HORARIOS_CADA_15_MINUTOS,
        coerce=texto_a_hora,
        label='Hasta las',
        help_text='Si es menor que "Desde las", la promo sigue después de medianoche.',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    dias = forms.TypedMultipleChoiceField(
        choices=DiaDeLaSemana.choices,
        coerce=int,
        label='Días',
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
    )

    class Meta:
        model = Promocion
        fields = ['nombre', 'tipo', 'precio_fijo', 'categorias', 'productos', 'dias', 'hora_desde', 'hora_hasta', 'activa']
        labels = {
            'nombre': 'Nombre',
            'tipo': 'Tipo de promoción',
            'precio_fijo': 'Precio fijo',
            'categorias': 'Categorías en promoción',
            'productos': 'Productos sueltos en promoción',
            'activa': 'Activa',
        }
        help_texts = {
            'precio_fijo': 'Solo para "Precio fijo": lo que se cobra cada unidad durante la promo.',
            'categorias': 'Entran todos los productos de las categorías tildadas.',
            'productos': 'Opcional, para sumar productos de otras categorías.',
        }
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Happy hour cervezas'}),
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'precio_fijo': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'}),
            'categorias': forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
            'productos': forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
            'activa': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['categorias'].queryset = Categorias.objects.order_by('nombre')
        self.fields['productos'].queryset = Productos.objects.filter(
            Q(activo=True) | Q(id__in=self.productos_ya_elegidos())
        ).order_by('categoria__nombre', 'nombre')
        self.initial['dias'] = sorted(self.instance.dias_elegidos)
        self.initial['hora_desde'] = f'{self.instance.hora_desde:%H:%M}' if self.instance.hora_desde else '18:00'
        self.initial['hora_hasta'] = f'{self.instance.hora_hasta:%H:%M}' if self.instance.hora_hasta else '21:00'

    def productos_ya_elegidos(self):
        return Promocion.productos.through.objects.filter(promocion_id=self.instance.pk).values('productos_id')

    def clean_precio_fijo(self):
        precio_fijo = self.cleaned_data['precio_fijo']
        if precio_fijo is not None and precio_fijo < 0:
            raise forms.ValidationError('No puede ser negativo.')
        return precio_fijo

    def clean_dias(self):
        return ','.join(str(dia) for dia in sorted(self.cleaned_data['dias']))

    def clean(self):
        datos = super().clean()
        if datos.get('tipo') == TipoPromocion.PRECIO_FIJO and datos.get('precio_fijo') is None:
            self.add_error('precio_fijo', 'Poné el precio que se cobra durante la promo.')
        if not datos.get('categorias') and not datos.get('productos'):
            raise forms.ValidationError('Elegí al menos una categoría o un producto.')
        return datos
