from django.db import models


class Order(models.Model):
    """Exists so a test can run a real ORM query with parameters."""

    reference = models.CharField(max_length=200)
    note = models.CharField(max_length=200)

    class Meta:
        app_label = "project"

    def __str__(self) -> str:
        return self.reference
