package bar.contracultura.celular;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.TextView;

public class PantallaDelBar extends Activity {
    private static final String DIRECCION_GUARDADA = "direccion";
    private static final long ESPERA_MAXIMA_EN_MILISEGUNDOS = 15000;

    private final Handler reloj = new Handler(Looper.getMainLooper());
    private final Runnable avisoDeDemora = this::abandonarLaEspera;
    private SharedPreferences preferencias;
    private WebView navegador;
    private View pantallaDeConexion;
    private TextView mensaje;
    private EditText campoDeDireccion;

    @Override
    protected void onCreate(Bundle estadoAnterior) {
        super.onCreate(estadoAnterior);
        setContentView(R.layout.pantalla_del_bar);
        preferencias = getPreferences(MODE_PRIVATE);
        navegador = findViewById(R.id.navegador);
        pantallaDeConexion = findViewById(R.id.pantalla_de_conexion);
        mensaje = findViewById(R.id.mensaje);
        campoDeDireccion = findViewById(R.id.campo_de_direccion);
        findViewById(R.id.boton_conectar).setOnClickListener(boton -> conectar());
        campoDeDireccion.setOnEditorActionListener((campo, accion, tecla) -> {
            conectar();
            return true;
        });
        prepararNavegador();
        mostrarConexion(R.string.explicacion);
        if (preferencias.contains(DIRECCION_GUARDADA)) {
            campoDeDireccion.setText(preferencias.getString(DIRECCION_GUARDADA, ""));
            conectar();
        }
    }

    private void prepararNavegador() {
        WebSettings ajustes = navegador.getSettings();
        ajustes.setJavaScriptEnabled(true);
        ajustes.setDomStorageEnabled(true);
        ajustes.setUseWideViewPort(true);
        ajustes.setAllowFileAccess(false);
        ajustes.setAllowContentAccess(false);
        navegador.setWebChromeClient(new WebChromeClient());
    }

    private void conectar() {
        try {
            DireccionDelBar direccion = new DireccionDelBar(campoDeDireccion.getText().toString());
            preferencias.edit().putString(DIRECCION_GUARDADA, direccion.toString()).apply();
            campoDeDireccion.setText(direccion.toString());
            ocultarTeclado();
            mensaje.setText(R.string.conectando);
            reloj.removeCallbacks(avisoDeDemora);
            reloj.postDelayed(avisoDeDemora, ESPERA_MAXIMA_EN_MILISEGUNDOS);
            navegador.stopLoading();
            navegador.setWebViewClient(new ConexionConElBar(this, direccion));
            navegador.loadUrl(direccion.toString());
        } catch (DireccionInvalida error) {
            mostrarConexion(R.string.direccion_invalida);
        }
    }

    private void abandonarLaEspera() {
        navegador.setWebViewClient(new WebViewClient());
        navegador.stopLoading();
        mostrarSinConexion();
    }

    void mostrarSinConexion() {
        mostrarConexion(R.string.sin_conexion);
    }

    void mostrarPrograma() {
        reloj.removeCallbacks(avisoDeDemora);
        pantallaDeConexion.setVisibility(View.GONE);
    }

    private void mostrarConexion(int texto) {
        reloj.removeCallbacks(avisoDeDemora);
        mensaje.setText(texto);
        pantallaDeConexion.setVisibility(View.VISIBLE);
    }

    private void ocultarTeclado() {
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(campoDeDireccion.getWindowToken(), 0);
        campoDeDireccion.clearFocus();
    }

    @Override
    public void onBackPressed() {
        if (pantallaDeConexion.getVisibility() == View.GONE && navegador.canGoBack()) {
            navegador.goBack();
        } else {
            moveTaskToBack(true);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        navegador.onResume();
    }

    @Override
    protected void onPause() {
        navegador.onPause();
        CookieManager.getInstance().flush();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        reloj.removeCallbacks(avisoDeDemora);
        navegador.destroy();
        super.onDestroy();
    }
}
