# myapp/middleware.py
from django.urls import reverse
from django.http import Http404
from django.utils.deprecation import MiddlewareMixin


class RestrictStaffToAdminMiddleware(MiddlewareMixin):
    def process_request(self, request):
        if request.path.startswith(reverse("admin:index")):
            if not request.user.is_authenticated or not request.user.is_staff:
                raise Http404

