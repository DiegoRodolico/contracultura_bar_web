import bar.contracultura.celular.DireccionDelBar;
import bar.contracultura.celular.DireccionInvalida;

import java.util.List;
import java.util.Map;

public class PruebaDeDirecciones {
    private static final Map<String, String> VALIDAS = Map.of(
        "192.168.0.10", "http://192.168.0.10:8000/",
        " 192.168.0.10:8000 ", "http://192.168.0.10:8000/",
        "http://192.168.0.10:8000/", "http://192.168.0.10:8000/",
        "HTTP://192.168.0.10:8000/pedido?q=1", "http://192.168.0.10:8000/",
        "compu-del-bar:9000", "http://compu-del-bar:9000/"
    );
    private static final List<String> INVALIDAS = List.of(
        "", "   ", "hola que tal", "https://192.168.0.10", "javascript:alert(1)", "file:///etc/hosts",
        "http://", "192.168.0.10:puerto", "usuario@192.168.0.10", "..."
    );

    public static void main(String[] argumentos) throws Exception {
        for (Map.Entry<String, String> caso : VALIDAS.entrySet()) {
            verificar(new DireccionDelBar(caso.getKey()).toString().equals(caso.getValue()), caso.getKey());
        }
        for (String texto : INVALIDAS) {
            verificar(esInvalida(texto), texto);
        }
        DireccionDelBar direccion = new DireccionDelBar("192.168.0.10");
        verificar(direccion.incluye("http://192.168.0.10:8000/cocina"), "pagina del bar");
        verificar(!direccion.incluye("http://otro-sitio.com/"), "otro sitio");
        verificar(!direccion.incluye("http://192.168.0.10:80001/"), "otro puerto");
        System.out.println("Direcciones: " + (VALIDAS.size() + INVALIDAS.size() + 3) + " casos bien");
    }

    private static boolean esInvalida(String texto) {
        try {
            new DireccionDelBar(texto);
            return false;
        } catch (DireccionInvalida error) {
            return true;
        }
    }

    private static void verificar(boolean resultado, String caso) {
        if (!resultado) {
            throw new AssertionError("Falla con: " + caso);
        }
    }
}
