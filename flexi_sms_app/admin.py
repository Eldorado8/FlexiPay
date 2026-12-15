from django.contrib import admin

from .models import Client, Payment


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("full_name", "phone_number", "account_number", "sms_consent")
    search_fields = ("full_name", "phone_number", "account_number")
    list_filter = ("sms_consent",)


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = (
        "client",
        "amount_paid",
        "currency",
        "payment_date",
        "sms_status",
    )
    list_select_related = ("client",)
    search_fields = (
        "client__full_name",
        "client__phone_number",
        "client__account_number",
        "transaction_reference",
    )
    list_filter = ("sms_status", "payment_method", "payment_date")
    readonly_fields = ("sms_message", "provider_message_id", "sms_sent_at")
