package bar.contracultura.celular;

import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public class ConexionConElBar extends WebViewClient {
    private final PantallaDelBar pantalla;
    private final DireccionDelBar direccion;
    private boolean hayConexion = true;

    public ConexionConElBar(PantallaDelBar pantalla, DireccionDelBar direccion) {
        this.pantalla = pantalla;
        this.direccion = direccion;
    }

    @Override
    public boolean shouldOverrideUrlLoading(WebView navegador, WebResourceRequest pedido) {
        return !direccion.incluye(pedido.getUrl().toString());
    }

    @Override
    public void onReceivedError(WebView navegador, WebResourceRequest pedido, WebResourceError error) {
        if (pedido.isForMainFrame()) {
            hayConexion = false;
            pantalla.mostrarSinConexion();
        }
    }

    @Override
    public void onPageCommitVisible(WebView navegador, String pagina) {
        if (hayConexion) {
            pantalla.mostrarPrograma();
        }
    }
}
