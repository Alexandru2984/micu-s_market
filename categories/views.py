from django.db.models import Count, Q
from django.shortcuts import render

from .models import Category


def category_list_view(request):
    categories = Category.objects.filter(is_active=True).annotate(
        active_listings_count=Count("listings", filter=Q(listings__status="active")),
    ).order_by("order", "name")
    return render(request, "categories/list.html", {"categories": categories})


def category_detail_view(request):
    return category_list_view(request)


def subcategory_detail_view(request):
    return category_list_view(request)
