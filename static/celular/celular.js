const SEGUNDOS_ENTRE_ACTUALIZACIONES_DEL_CELULAR = 8;
const contenido = () => document.getElementById('contenido');
let enviosPendientes = 0;
let ultimoEnvio = Promise.resolve();

function avisar(texto) {
    document.getElementById('avisoDeConexion')?.remove();
    const aviso = document.createElement('div');
    aviso.id = 'avisoDeConexion';
    aviso.className = 'avisos';
    aviso.innerHTML = '<div class="alert alert-danger"></div>';
    aviso.firstChild.textContent = texto;
    contenido().prepend(aviso);
}

function ocultarAvisosViejos() {
    document.querySelectorAll('.avisos .alert-success, .avisos .alert-info').forEach(aviso => setTimeout(() => aviso.remove(), 3500));
}

async function traerPagina(direccion, opciones) {
    const respuesta = await fetch(direccion, opciones);
    const destino = new URL(respuesta.url);
    if (destino.pathname !== location.pathname) {
        location.href = respuesta.url;
        return null;
    }
    if (!respuesta.ok) throw new Error(respuesta.status);
    return new DOMParser().parseFromString(await respuesta.text(), 'text/html');
}

function mostrarPagina(pagina) {
    if (!pagina) return;
    contenido().replaceWith(pagina.getElementById('contenido'));
    document.dispatchEvent(new Event('contenido-nuevo'));
    ocultarAvisosViejos();
}

async function enviarSinRecargar(formulario, boton, datos) {
    try {
        const pagina = await traerPagina(formulario.getAttribute('action'), {method: 'POST', body: datos});
        bootstrap.Offcanvas.getInstance(formulario.closest('.offcanvas'))?.hide();
        document.querySelectorAll('.offcanvas-backdrop').forEach(fondo => fondo.remove());
        document.body.removeAttribute('style');
        mostrarPagina(pagina);
    } catch (error) {
        delete formulario.dataset.enviado;
        boton?.classList.remove('enviando');
        avisar('No se pudo confirmar el cambio. Revisá el wifi y mirá el pedido antes de repetirlo.');
    } finally {
        enviosPendientes -= 1;
    }
}

document.addEventListener('submit', evento => {
    const formulario = evento.target;
    if (evento.defaultPrevented || !formulario.matches('[data-sin-recargar]')) return;
    evento.preventDefault();
    const datos = new FormData(formulario);
    if (evento.submitter?.name) datos.append(evento.submitter.name, evento.submitter.value);
    evento.submitter?.classList.add('enviando');
    enviosPendientes += 1;
    ultimoEnvio = ultimoEnvio.then(() => enviarSinRecargar(formulario, evento.submitter, datos));
});

async function actualizarSola() {
    const hojaAbierta = document.querySelector('.offcanvas.show');
    if (document.hidden || enviosPendientes || hojaAbierta || !document.querySelector('[data-actualizar]')) return;
    try {
        const pagina = await traerPagina(location.href);
        const nueva = pagina?.querySelector('[data-actualizar]');
        const actual = document.querySelector('[data-actualizar]');
        if (nueva && actual && nueva.innerHTML !== actual.innerHTML) actual.replaceWith(nueva);
        document.getElementById('avisoDeConexion')?.remove();
    } catch (error) {
        avisar('Sin conexión con el bar. Revisá el wifi.');
    }
}

setInterval(actualizarSola, SEGUNDOS_ENTRE_ACTUALIZACIONES_DEL_CELULAR * 1000);
document.addEventListener('visibilitychange', actualizarSola);
ocultarAvisosViejos();
