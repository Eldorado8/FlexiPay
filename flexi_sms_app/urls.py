from django.urls import path

from . import views


urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("payments/add/", views.add_payment, name="add_payment"),
    path("payments/import/", views.import_csv, name="import_csv"),
    path("payments/<int:payment_id>/send-sms/", views.send_sms, name="send_sms"),
    path("payments/csv-template/", views.csv_template, name="csv_template"),
]
