from django.db import models


class Experiment(models.Model):
    title = models.CharField(max_length=120)
    hypothesis = models.TextField(blank=True)
    control = models.CharField(max_length=30, default="A")
    traffic = models.JSONField(default=dict)
    min_users = models.PositiveIntegerField(default=300)
    practical_effect = models.FloatField(default=0)
    enrollment_end = models.DateField(null=True, blank=True)
    data_through = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=120, blank=True)
    demo_key = models.CharField(max_length=40, unique=True, null=True, blank=True)
    resolution = models.CharField(max_length=30, blank=True)
    decision_note = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    @property
    def variants(self):
        return [self.control, *(x for x in sorted(self.traffic) if x != self.control)]


class Assignment(models.Model):
    experiment = models.ForeignKey(Experiment, on_delete=models.CASCADE, related_name="assignments")
    subject = models.CharField(max_length=160)
    variant = models.CharField(max_length=30)
    at = models.DateTimeField()
    device = models.CharField(max_length=60, blank=True)
    channel = models.CharField(max_length=60, blank=True)

    class Meta:
        indexes = [models.Index(fields=["experiment", "subject", "at"])]


class Event(models.Model):
    experiment = models.ForeignKey(Experiment, on_delete=models.CASCADE, related_name="events")
    event_id = models.CharField(max_length=160)
    subject = models.CharField(max_length=160)
    name = models.CharField(max_length=80)
    at = models.DateTimeField()
    value = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["experiment", "subject", "at"])]


class Metric(models.Model):
    experiment = models.ForeignKey(Experiment, on_delete=models.CASCADE, related_name="metrics")
    title = models.CharField(max_length=80)
    kind = models.CharField(max_length=20)
    role = models.CharField(max_length=20)
    events = models.JSONField(default=list)
    window = models.PositiveIntegerField(default=48)
    delay = models.PositiveIntegerField(default=0)
    direction = models.CharField(max_length=8, default="higher")
    tolerance = models.FloatField(default=0)
    exploratory = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]
