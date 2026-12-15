from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Client(models.Model):
    full_name = models.CharField(max_length=200)
    phone_number = models.CharField(max_length=20)
    account_number = models.CharField(max_length=100, blank=True)
    sms_consent = models.BooleanField(default=False)
    consent_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["full_name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["account_number"],
                condition=~Q(account_number=""),
                name="unique_nonempty_client_account",
            ),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.phone_number})"


class Payment(models.Model):
    class SmsStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="payments")
    amount_paid = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    currency = models.CharField(max_length=3, blank=True)
    payment_date = models.DateField(default=timezone.localdate)
    transaction_reference = models.CharField(max_length=100, blank=True)
    payment_method = models.CharField(max_length=100, blank=True)
    additional_fields = models.JSONField(default=dict, blank=True)
    sms_status = models.CharField(
        max_length=10,
        choices=SmsStatus,
        default=SmsStatus.PENDING,
    )
    sms_message = models.TextField(blank=True)
    provider_message_id = models.CharField(max_length=100, blank=True)
    last_sms_error = models.CharField(max_length=500, blank=True)
    sms_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount_paid__gt=0),
                name="payment_amount_must_be_positive",
            ),
        ]

    def __str__(self):
        return f"{self.client.full_name}: {self.amount_paid} {self.currency}".strip()
