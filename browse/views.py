# -*- encoding: utf-8 -*-
import json
from datetime import datetime
from datetime import timezone
import mimetypes
from math import ceil
from pathlib import Path
from typing import List
import numpy as np

from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse, Http404, FileResponse
from django.views.generic.base import View
from django.views.generic.detail import DetailView
from django.views.generic.list import ListView
from django.contrib.auth.models import User, Group
from django.shortcuts import render, redirect, get_object_or_404

from rest_framework import viewsets, permissions, status, renderers
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import api_view, permission_classes, action
from rest_framework.pagination import PageNumberPagination

import instrumentdb
from browse.models import Entity, Quantity, DataFile, FormatSpecification, Release
from browse.serializers import (
    UserSerializer,
    GroupSerializer,
    FormatSpecificationSerializer,
    EntitySerializer,
    QuantitySerializer,
    DataFileSerializer,
    ReleaseSerializer,
    UserSigninSerializer,
)

from rest_framework.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND, HTTP_200_OK
from rest_framework.response import Response
from rest_framework.authtoken.models import Token

from rest_framework.permissions import AllowAny

from instrumentdb.authentication import (
    token_expire_handler,
    expires_in,
    is_token_expired,
)

from django.http import JsonResponse

import logging

logger = logging.getLogger(__name__)

ADMIN_ONLY_HTTP_METHODS = ["POST", "PUT", "PATCH", "DELETE"]

mimetypes.init()


###########################################################################


class UserView(DetailView):
    model = User
    template_name = "browse/user_detail.html"

    def get_object(self):
        obj = get_object_or_404(User, username=self.kwargs["username"])
        return obj


###########################################################################


@login_required
def entity_tree_view(request):
    return render(
        request,
        Path("browse") / "entity_list.html",
        {"object_list": Entity.objects.all()},
    )


class EntityView(LoginRequiredMixin, DetailView):
    model = Entity

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        from .custom import create_entity_view_context

        create_entity_view_context(context)

        return context


###########################################################################


class QuantityView(LoginRequiredMixin, DetailView):
    model = Quantity

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        from .custom import create_quantity_view_context

        create_quantity_view_context(context)

        return context


###########################################################################


class DataFileView(LoginRequiredMixin, DetailView):
    model = DataFile

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        from .custom import create_datafile_view_context

        create_datafile_view_context(context)

        return context


class FormatSpecificationListView(LoginRequiredMixin, ListView):
    model = FormatSpecification


class FormatSpecificationDownloadView(LoginRequiredMixin, View):
    def get(self, request, pk):
        "Allow the user to download a data file"

        cur_object = get_object_or_404(FormatSpecification, pk=pk)
        file_data = cur_object.doc_file

        try:
            file_data.open()
        except ValueError:
            raise Http404(
                "The format specification file was not uploaded to the database"
            )

        data = file_data.read()
        resp = HttpResponse(data, content_type=cur_object.doc_mime_type)

        resp["Content-Disposition"] = 'filename="{0}"'.format(
            cur_object.get_sensible_file_name()
        )
        return resp


class DataFileDownloadView(LoginRequiredMixin, View):
    def get(self, request, pk):
        "Allow the user to download a data file"

        cur_object = get_object_or_404(DataFile, pk=pk)
        file_data = cur_object.file_data
        try:
            file_data.open()
        except ValueError:
            raise Http404("The data file was not uploaded to the database")

        data = file_data.read()
        resp = HttpResponse(
            data, content_type=cur_object.quantity.format_spec.file_mime_type
        )
        resp["Content-Disposition"] = 'attachment; filename="{0}"'.format(
            Path(cur_object.name).name
        )
        return resp


class DataFilePlotDownloadView(LoginRequiredMixin, View):
    def get(self, request, pk):
        "Allow the user to download the plot associated with a data file"

        cur_object = get_object_or_404(DataFile, pk=pk)
        plot_file_data = cur_object.plot_file

        try:
            plot_file_data.open()
        except ValueError:
            raise Http404("The plot file was not uploaded to the database")

        data = plot_file_data.read()
        resp = HttpResponse(data, content_type=cur_object.plot_mime_type)

        resp["Content-Disposition"] = 'attachment; filename="{name}{ext}"'.format(
            name=Path(cur_object.name).name,
            ext=mimetypes.guess_extension(cur_object.plot_mime_type),
        )
        return resp


@login_required
def download_release_document(request, pk):
    cur_object = get_object_or_404(Release, pk=pk)
    release_document_data = cur_object.release_document

    try:
        release_document_data.open()
    except ValueError:
        raise Http404("The release document was not uploaded to the database")

    data = release_document_data.read()
    resp = HttpResponse(data, content_type=cur_object.release_document_mime_type)

    resp["Content-Disposition"] = 'filename="{name}{ext}"'.format(
        name=cur_object.tag,
        ext=mimetypes.guess_extension(cur_object.release_document_mime_type),
    )
    return resp


###########################################################################


class ReleaseListView(LoginRequiredMixin, ListView):
    model = Release

    ordering = ["-tag"]


class ReleaseView(LoginRequiredMixin, DetailView):
    model = Release

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        from .custom import create_release_view_context

        create_release_view_context(context)

        return context


class ReleaseDownloadView(LoginRequiredMixin, View):
    def get(self, request, pk):
        "Allow the user to download a release JSON file"

        cur_object = get_object_or_404(Release, pk=pk)
        file_data = cur_object.json_file
        file_data.open()
        data = file_data.read()
        resp = HttpResponse(
            data,
            content_type="application/json",
        )
        resp["Content-Disposition"] = 'attachment; filename="schema_{0}.json"'.format(
            cur_object.tag,
        )
        return resp


class TarballDownloadView(LoginRequiredMixin, View):
    def get(self, request, pk):
        release = get_object_or_404(Release, pk=pk)
        tarball = release.tarball
        tarball.open("rb")

        return FileResponse(
            tarball,
            as_attachment=True,
            filename=f"{release.tag}.tar.gz",
            content_type="application/gzip",
        )


################################################################################
# REST API


# This is used to create an API endpoint to download files
class PassthroughRenderer(renderers.BaseRenderer):
    """
    Return data as-is. View should supply a Response.
    """

    media_type = ""
    format = ""

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer

    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [permissions.IsAdminUser]


class GroupViewSet(viewsets.ModelViewSet):
    queryset = Group.objects.all()
    serializer_class = GroupSerializer

    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [permissions.IsAdminUser]


class FormatSpecificationViewSet(viewsets.ModelViewSet):
    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]

    # permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in ADMIN_ONLY_HTTP_METHODS:
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    queryset = FormatSpecification.objects.all()
    serializer_class = FormatSpecificationSerializer

    @action(methods=["get"], detail=True, renderer_classes=(PassthroughRenderer,))
    def download(self, request, *args, **kwargs):
        instance = self.get_object()
        if not instance.doc_file:
            raise Http404()

        file_handle = instance.doc_file.open()
        response = FileResponse(file_handle, content_type=instance.doc_mime_type)
        response["Content-Length"] = instance.doc_file.size
        response["Content-Disposition"] = (
            f'attachment; filename="{instance.doc_file_name}"'
        )
        return response


class EntityViewSet(viewsets.ModelViewSet):
    queryset = Entity.objects.all()
    serializer_class = EntitySerializer

    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]
    # permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in ADMIN_ONLY_HTTP_METHODS:
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    def retrieve(self, request, pk):
        ent = get_object_or_404(Entity, pk=pk)
        serializer = EntitySerializer(ent, context={"request": request})
        return Response(serializer.data)


class QuantityViewSet(viewsets.ModelViewSet):
    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]
    # permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in ADMIN_ONLY_HTTP_METHODS:
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    queryset = Quantity.objects.all()
    serializer_class = QuantitySerializer


class DataFileViewSet(viewsets.ModelViewSet):
    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]
    # permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in ADMIN_ONLY_HTTP_METHODS:
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    @action(methods=["get"], detail=True, renderer_classes=(PassthroughRenderer,))
    def download(self, request, *args, **kwargs):
        instance = self.get_object()
        if not instance.file_data:
            raise Http404()

        file_handle = instance.file_data.open()
        response = FileResponse(
            file_handle, content_type=instance.quantity.format_spec.file_mime_type
        )
        response["Content-Length"] = instance.file_data.size
        response["Content-Disposition"] = f'attachment; filename="{instance.name}"'
        return response

    @action(methods=["get"], detail=True, renderer_classes=(PassthroughRenderer,))
    def plot(self, request, *args, **kwargs):
        instance = self.get_object()
        if not instance.plot_file_data:
            raise Http404()

        file_handle = instance.file_data.open()
        response = FileResponse(file_handle, content_type=instance.plot_mime_type)
        response["Content-Length"] = instance.file_data.size
        response["Content-Disposition"] = f'attachment; filename="{instance.name}"'
        return response

    queryset = DataFile.objects.all()
    serializer_class = DataFileSerializer


class ReleasePagination(PageNumberPagination):
    page_size = 1
    page_size_query_param = "page_size"
    max_page_size = 3


class ReleaseViewSet(viewsets.ModelViewSet):
    # Enable dots to be used in release tag names. See
    # https://stackoverflow.com/questions/27963899/django-rest-framework-using-dot-in-url

    authentication_classes = [
        instrumentdb.authentication.ExpiringTokenAuthentication,
        SessionAuthentication,
    ]
    pagination_class = ReleasePagination

    def get_permissions(self):
        if self.request.method in ADMIN_ONLY_HTTP_METHODS:
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    lookup_value_regex = r"[\w.-]+"
    queryset = Release.objects.all()
    serializer_class = ReleaseSerializer


################################################################################


def navigate_tree_of_entities(url_components: List[str]) -> Entity:
    # Filter out empty components. (This can be the case if e.g. the
    # caller mistakenly writes two `/` characters, like in
    # `/tree/satellite//telescope/cad`.)
    url_components = [x for x in url_components if x != ""]

    if not url_components:
        raise Http404("Empty path to entity")

    matching_entries = Entity.objects.filter(name=url_components[0])

    # We are looking for a root node
    depth0_entry = None
    for cur_entry in matching_entries:
        if cur_entry.is_root_node():
            if depth0_entry is None:
                depth0_entry = cur_entry
            else:
                raise Http404(f"more than one root node with name {url_components[0]}")

    cur_obj = depth0_entry

    if len(url_components) == 1:
        return cur_obj

    try:
        for comp in url_components[1:-1]:
            cur_obj = cur_obj.get_children().get(name=comp)
    except (Entity.DoesNotExist, AttributeError):
        raise ValueError("Invalid path {}".format("/".join(url_components)))

    last_name = url_components[-1]
    if last_name.endswith("/"):
        last_name = last_name[:-1]

    if cur_obj is None:
        raise ValueError(
            "no matching item for path '{}'".format("/".join(url_components))
        )

    try:
        return cur_obj.quantities.get(name=last_name)
    except Quantity.DoesNotExist:
        matching_entries = Entity.objects.filter(name=last_name, parent=cur_obj)
        if len(matching_entries) == 0:
            raise Http404(
                f"No entity found with name {last_name} in URL {'/'.join(url_components)}"
            )
        if len(matching_entries) > 1:
            raise ValueError(
                f"More than one entry matched the name {last_name} "
                f"in the children of {cur_obj.name}"
            )

        return matching_entries[0]


def api_response_error(message: str, status: int) -> HttpResponse:
    return HttpResponse(json.dumps({"error": message}).encode("utf-8"), status=status)


def entity_reference_view(request, reference: str):
    """
    Access an entity through its path

    If `reference` is `/satellite/LFT`, the result of this
    function will be a redirect to the
    """
    try:
        cur_obj = navigate_tree_of_entities(url_components=reference.split("/"))
    except ValueError as err:
        return api_response_error(message=str(err), status=status.HTTP_400_BAD_REQUEST)
    except Http404 as err:
        return api_response_error(message=str(err), status=status.HTTP_400_BAD_REQUEST)

    if isinstance(cur_obj, Quantity):
        return redirect("quantity-detail", cur_obj.uuid)
    elif isinstance(cur_obj, Entity):
        return redirect("entity-detail", cur_obj.uuid)
    else:
        return api_response_error(
            message=f"invalid reference '{reference}'",
            status=status.HTTP_400_BAD_REQUEST,
        )


def release_view(request, rel_name: str, reference: str, browse_view=False):
    # If browse_view is True, redirect to browse/data_files/uuid
    # If browse_view is False, redirect to api/data_files/uuid

    release = get_object_or_404(Release, tag=rel_name)

    # The "reference" here is the part of the URL that includes the
    # list of entities and the quantity. For instance, if "reference"
    # is "mft/detectors/det0a/noise_properties", this is the meaning
    # of its parts:
    #
    #     mft / detectors / det0a / noise_properties
    #     |---------------------|   |--------------|
    #               ^                      ^
    #               |                      |
    #      sequence of entities         quantity

    url_components = reference.split("/")

    try:
        cur_obj = navigate_tree_of_entities(url_components=url_components[:-1])

        quantity_name = url_components[-1]
        quantity = get_object_or_404(cur_obj.quantities, name=quantity_name)
        data_file = get_object_or_404(
            quantity.data_files, release_tags__tag=release.tag
        )
    except ValueError as err:
        return api_response_error(message=str(err), status=status.HTTP_400_BAD_REQUEST)
    except Http404 as err:
        return api_response_error(message=str(err), status=status.HTTP_400_BAD_REQUEST)

    if browse_view:
        return redirect("data-file-view", data_file.uuid)
    else:
        return redirect("datafile-detail", data_file.uuid)


def api_release_view(request, rel_name, reference):
    return release_view(request, rel_name, reference, browse_view=False)


def browse_release_view(request, rel_name, reference):
    return release_view(request, rel_name, reference, browse_view=True)


@api_view(["POST"])
@permission_classes(
    (AllowAny,)
)  # here we specify permission by default we set IsAuthenticated
def login_request(request):
    login_serializer = UserSigninSerializer(
        data=request.data, context={"request": request}
    )
    if not login_serializer.is_valid():
        return Response(login_serializer.errors, status=HTTP_400_BAD_REQUEST)

    user = authenticate(
        username=login_serializer.data["username"],
        password=login_serializer.data["password"],
    )
    if not user:
        return Response(
            {"detail": "Invalid Credentials or account not active"},
            status=HTTP_404_NOT_FOUND,
        )

    token, created = Token.objects.get_or_create(user=user)

    if not created and not is_token_expired(token):
        # update the created time of the token to keep it valid
        token.created = datetime.utcnow().replace(tzinfo=timezone.utc)
        token.save()

    # token_expire_handler will check, if the token is expired it will generate new one
    is_expired, token = token_expire_handler(token)
    user_serialized = UserSerializer(user, context={"request": request})

    groups_array = []
    for key in list(user.groups.values()):
        groups_array.append(key["name"])

    return Response(
        {
            "user": user_serialized.data["username"],
            "groups:": groups_array,
            "token": token.key,
            "token_expires_in_minutes": int(
                ceil(expires_in(token).total_seconds()) // 60
            ),
        },
        status=HTTP_200_OK,
    )


@login_required
def focal_plane_ui_view(request):
    detector_files = DataFile.objects.filter(name="detector_info").prefetch_related(
        "release_tags"
    )

    uuids = []
    pointing_u_v_list = []
    channel = []
    pol = []
    sizes = []

    ss = [150, 130, 85, 70, 40, 30]

    for data_file in detector_files:
        uuids.append(str(data_file.uuid))

        metadata_dict = json.loads(data_file.metadata or "{}")
        pointing_u_v_list.append(metadata_dict["pointing_u_v"])

        detector_channel = metadata_dict["channel"]
        channel.append(detector_channel)
        pol.append(int(np.rad2deg(metadata_dict["pol_angle_rad"])))

        if detector_channel[:2] == "L1":
            sizes.append(1000 / ss[5])
        elif detector_channel[:2] == "L2":
            sizes.append(1000 / ss[4])
        elif detector_channel[:2] == "M1":
            sizes.append(1000 / ss[3])
        elif detector_channel[:2] == "M2":
            sizes.append(1000 / ss[2])
        elif detector_channel[:2] == "H1":
            sizes.append(1000 / ss[1])
        elif detector_channel[:2] == "H2":
            sizes.append(1000 / ss[0])

    pol = np.array(pol)
    sizes = np.array(sizes)
    channel = np.array(channel)

    x_values = np.array([point[0] for point in pointing_u_v_list])
    y_values = np.array([point[1] for point in pointing_u_v_list])
    coords = np.column_stack((x_values, y_values))

    unique_coords, unique_indices, inverse_indices = np.unique(
        coords, axis=0, return_index=True, return_inverse=True
    )

    coord_to_indices = {}
    for idx, coord_idx in enumerate(inverse_indices):
        coord_tuple = tuple(unique_coords[coord_idx])
        coord_to_indices.setdefault(coord_tuple, []).append(idx)

    uuids_unique = np.empty(len(unique_coords), dtype=object)
    for i, coord in enumerate(unique_coords):
        indices = coord_to_indices[tuple(coord)]
        uuids_unique[i] = [uuids[idx] for idx in indices]

    # Find releases associated with these detector files.
    release_tags = {
        release.tag
        for data_file in detector_files
        for release in data_file.release_tags.all()
    }
    releases = Release.objects.filter(tag__in=release_tags).order_by("rel_date", "tag")

    context = {
        "x_values": json.dumps(unique_coords[:, 0].tolist()),
        "y_values": json.dumps(unique_coords[:, 1].tolist()),
        "uuids": json.dumps(uuids_unique.tolist()),
        "channel": json.dumps(channel[unique_indices].tolist()),
        "pol": json.dumps(pol[unique_indices].tolist()),
        "size": json.dumps(sizes[unique_indices].tolist()),
        "releases": releases,
    }

    return render(request, "browse/focalplane_ui.html", context)


@login_required
def handle_plot_click(request):
    try:
        uuid_string = request.GET.get("uuid")
        release_tag = request.GET.get("release")

        if not uuid_string:
            return JsonResponse(
                {"error": "uuid parameter is required"},
                status=400,
            )

        if not release_tag:
            return JsonResponse(
                {"error": "release parameter is required"},
                status=400,
            )

        uuids = [u.strip() for u in uuid_string.split(",") if u.strip()]

        data_queryset = (
            DataFile.objects.filter(
                uuid__in=uuids,
                release_tags__tag=release_tag,
            )
            .values("uuid", "metadata")
            .distinct()
        )

        if not data_queryset.exists():
            return JsonResponse(
                {"error": "No data found for these uuids in this release"},
                status=404,
            )

        result = {}
        for item in data_queryset:
            uuid_key = str(item["uuid"])
            metadata = item["metadata"]

            if isinstance(metadata, str):
                result[uuid_key] = json.loads(metadata)
            else:
                result[uuid_key] = metadata

        return JsonResponse(result)

    except Exception as e:
        logger.error("Error in handle_plot_click: %s", str(e))
        return JsonResponse({"error": str(e)}, status=500)


@login_required
def get_full_path(request):
    uuid_string = request.GET.get("uuid")
    release_tag = request.GET.get("release")

    if not uuid_string or not release_tag:
        return JsonResponse(
            {"error": "uuid and release are required"},
            status=400,
        )

    data_file = DataFile.objects.filter(uuid=uuid_string).first()
    if data_file is None:
        return JsonResponse({"error": "Data file not found"}, status=404)

    if not data_file.release_tags.filter(tag=release_tag).exists():
        return JsonResponse(
            {"error": "Release not associated with this file"}, status=400
        )

    return JsonResponse(
        f"{data_file.full_path.rstrip('/')}/{release_tag}",
        safe=False,
    )
