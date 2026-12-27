package bar.contracultura.celular;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class DireccionDelBar {
    private static final Pattern FORMATO = Pattern.compile("(?:http://)?([a-z0-9.-]+)(?::(\\d{1,5}))?(?:/.*)?");
    private static final String PUERTO_HABITUAL = "8000";

    private final URI direccion;

    public DireccionDelBar(String textoEscrito) throws DireccionInvalida {
        Matcher partes = FORMATO.matcher(textoEscrito.trim().toLowerCase());
        if (!partes.matches()) {
            throw new DireccionInvalida();
        }
        String puerto = partes.group(2) == null ? PUERTO_HABITUAL : partes.group(2);
        try {
            direccion = new URI("http://" + partes.group(1) + ":" + puerto + "/").parseServerAuthority();
        } catch (URISyntaxException error) {
            throw new DireccionInvalida();
        }
    }

    public boolean incluye(String pagina) {
        return pagina.startsWith(direccion.toString());
    }

    @Override
    public String toString() {
        return direccion.toString();
    }
}
