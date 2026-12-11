from .local import *
MEDIA_ROOT = "/code/admin_panel/media"
CSRF_TRUSTED_ORIGINS = ["https://*.app.github.dev"]

CSRF_TRUSTED_ORIGINS = ["https://*.app.github.dev", "http://localhost:8000"]

CSRF_TRUSTED_ORIGINS = ["https://github.dev", "https://*.app.github.dev"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

CSRF_TRUSTED_ORIGINS = ["https://github.dev", "https://*.app.github.dev"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

DEBUG = True
CSRF_TRUSTED_ORIGINS = ["https://github.dev", "https://*.app.github.dev"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

ALLOWED_CIDR_NETS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "glorious-parakeet-965g794rwg4xfpq65-8000.app.github.dev", ".app.github.dev"]

ALLOWED_CIDR_NETS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
ALLOWED_HOSTS = [".app.github.dev", "glorious-parakeet-965g794rwg4xfpq65-8000.app.github.dev", "localhost", "127.0.0.1"]

CSRF_TRUSTED_ORIGINS = ["http://localhost:8000", "https://localhost:8000", "https://*.app.github.dev", "https://github.dev"]
