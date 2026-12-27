CARPETAS_DE_PLANTILLAS = {
    True: ('celular/', ''),
    False: ('',),
}


class CelularMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.es_celular = 'Mobi' in request.headers.get('User-Agent', '')
        return self.get_response(request)


def plantillas(request, nombre):
    return [f'{carpeta}{nombre}' for carpeta in CARPETAS_DE_PLANTILLAS[request.es_celular]]


def celular_en_plantillas(request):
    return {'es_celular': getattr(request, 'es_celular', False)}
