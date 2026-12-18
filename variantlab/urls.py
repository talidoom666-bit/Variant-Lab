from django.urls import path

from experiments import views

urlpatterns = [
    path("", views.index, name="index"),
    path("experiments/new/", views.configure, name="new"),
    path("experiments/<int:pk>/", views.report, name="report"),
    path("experiments/<int:pk>/edit/", views.configure, name="edit"),
    path("experiments/<int:pk>/data/", views.data, name="data"),
    path("experiments/<int:pk>/metrics/", views.metrics, name="metrics"),
    path("experiments/<int:pk>/decision/", views.decision, name="decision"),
    path("experiments/<int:pk>/export.csv", views.export, name="export"),
    path("planning/", views.planning, name="planning"),
    path("guide/", views.guide, name="guide"),
    path("healthz/", views.health, name="health"),
]
