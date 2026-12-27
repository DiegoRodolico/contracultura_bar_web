(function() {
    const SECCION_SEGUN_PARTE = {'': 'pedido', agregar: 'agregar', categoria: 'agregar', cobrar: 'cobrar', pagos: 'cobrar', mas: 'mas'};
    const VOLVER_SEGUN_PARTE = {categoria: '#agregar'};
    const volver = document.getElementById('volver');
    let textoBuscado = '';

    const simplificar = texto => texto.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    const partesDeLaDireccion = () => location.hash.slice(1).split('-');

    function mostrarProductos(categoriaElegida) {
        const buscador = document.getElementById('buscarProducto');
        if (!buscador) return;
        if (buscador.value !== textoBuscado) buscador.value = textoBuscado;
        const texto = simplificar(textoBuscado.trim());
        const hayQueMostrar = Boolean(texto || categoriaElegida);
        let visibles = 0;
        document.querySelectorAll('.producto').forEach(producto => {
            const deLaCategoria = categoriaElegida === 'todas' || producto.dataset.categoria === categoriaElegida;
            const visible = texto ? simplificar(producto.dataset.buscar).includes(texto) : Boolean(categoriaElegida) && deLaCategoria;
            producto.hidden = !visible;
            visibles += visible;
        });
        const tarjeta = document.querySelector(`#categorias [data-categoria="${CSS.escape(categoriaElegida || '')}"]`);
        document.getElementById('categorias').hidden = hayQueMostrar;
        document.getElementById('listaDeProductos').hidden = !hayQueMostrar;
        document.getElementById('sinProductos').hidden = visibles > 0;
        document.getElementById('tituloDeProductos').textContent = texto ? 'Resultados' : tarjeta?.lastChild.textContent || '';
    }

    function mostrarSeccion() {
        const [parte, detalle] = partesDeLaDireccion();
        const existe = nombre => document.querySelector(`[data-seccion="${nombre}"]`);
        const elegida = existe(SECCION_SEGUN_PARTE[parte]) || existe('pedido');
        document.querySelectorAll('[data-seccion]').forEach(seccion => seccion.hidden = seccion !== elegida);
        document.querySelector('.btn-superior').hidden = elegida.dataset.seccion !== 'pedido';
        mostrarProductos(detalle);
    }

    function cambiarDeSeccion() {
        textoBuscado = '';
        mostrarSeccion();
        scrollTo(0, 0);
    }

    volver.addEventListener('click', evento => {
        const [parte] = partesDeLaDireccion();
        if (!parte) return;
        evento.preventDefault();
        location.replace(VOLVER_SEGUN_PARTE[parte] || '#');
    });

    document.addEventListener('click', evento => {
        const enlace = evento.target.closest('[data-reemplazar]');
        if (enlace) {
            evento.preventDefault();
            location.replace(enlace.dataset.reemplazar);
        }
        const conNota = evento.target.closest('[data-con-nota]');
        if (conNota) {
            const hoja = document.getElementById('hojaConNota');
            const formulario = hoja.querySelector('form');
            formulario.reset();
            formulario.producto.value = conNota.dataset.conNota;
            document.getElementById('hojaConNotaTitulo').textContent = conNota.closest('.producto').dataset.nombre;
            bootstrap.Offcanvas.getOrCreateInstance(hoja).show();
        }
    });

    document.addEventListener('input', evento => {
        if (evento.target.id !== 'buscarProducto') return;
        textoBuscado = evento.target.value;
        mostrarProductos(partesDeLaDireccion()[1]);
    });

    window.addEventListener('hashchange', cambiarDeSeccion);
    document.addEventListener('contenido-nuevo', mostrarSeccion);
    mostrarSeccion();
})();
