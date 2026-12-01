"""
URL configuration for conf project.

Routes every public URL of the NExUS system. Application URLs live in their own
apps; this module only wires them together plus the platform endpoints
(``/healthz/``), Django admin and CKEditor 5 uploads.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from accounts.views.health import health_check

urlpatterns = [
    path('healthz/', health_check, name='health_check'),
    path('', include('details.urls')),  # Public landing page
    path('', include('accounts.urls')),  # Auth routes
    path('', include('proposals.urls')),  # Proposal management
    path('admin/', admin.site.urls),
    # Rich-text editor image uploads (admin Page Content editor)
    path('ckeditor5/', include('django_ckeditor_5.urls')),
]

if settings.DEBUG:
    # Only runserver serves uploaded media itself; in production Vercel Blob
    # (or the configured S3 bucket) answers those URLs directly.
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
