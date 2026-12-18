import re

from django import forms

from .analysis import KINDS, ROLES
from .models import Experiment, Metric

EVENT_NAME = re.compile(r"^[^,\x00\r\n]{1,80}$")


class ExperimentForm(forms.ModelForm):
    variant_spec = forms.CharField(label="Группы и ожидаемые доли (%)", initial="A:50, B:50",
        help_text="От двух до четырёх вариантов. Сумма долей должна быть 100%.")
    control = forms.CharField(label="Контрольная группа", initial="A", max_length=30)
    enrollment_end = forms.DateField(label="Последний день набора (UTC)", required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    class Meta:
        model = Experiment
        fields = ["title", "hypothesis", "control", "min_users", "practical_effect", "enrollment_end"]
        labels = {"title": "Название", "hypothesis": "Гипотеза", "min_users": "Минимум наблюдений на группу",
                  "practical_effect": "Минимальный полезный эффект (необязательно)"}
        widgets = {"hypothesis": forms.Textarea(attrs={"rows": 3})}
        help_texts = {"practical_effect": "В единицах главной метрики: для конверсии 0,02 = 2 п.п. Ноль отключает порог."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["min_users"].min_value = 30
        self.fields["min_users"].widget.attrs["min"] = 30
        if self.instance.pk:
            self.initial["variant_spec"] = ", ".join(f"{key}:{value}" for key, value in self.instance.traffic.items())
            if self.instance.data_through:
                for field in ("control", "enrollment_end", "variant_spec", "min_users", "practical_effect"):
                    self.fields[field].disabled = True

    def clean_practical_effect(self):
        value = self.cleaned_data["practical_effect"]
        if not 0 <= value <= 1e12:
            raise forms.ValidationError("Введите конечное неотрицательное число.")
        return value

    def clean_min_users(self):
        n = self.cleaned_data["min_users"]
        if not 30 <= n <= 2000000:
            raise forms.ValidationError("Допустимо от 30 до 2 000 000 наблюдений.")
        return n

    def clean(self):
        cleaned = super().clean()
        if "variant_spec" not in cleaned:
            return cleaned
        try:
            groups = {}
            for entry in cleaned["variant_spec"].split(","):
                name, weight = (p.strip() for p in entry.split(":"))
                if not re.fullmatch(r"[\w -]{1,30}", name) or name in groups or not 1 <= int(weight) <= 99:
                    raise ValueError()
                groups[name] = int(weight)
            if not 2 <= len(groups) <= 4 or sum(groups.values()) != 100:
                raise ValueError()
        except ValueError:
            self.add_error("variant_spec", "Например: A:50, B:30, C:20. Имена уникальны, сумма долей равна 100.")
            return cleaned
        if cleaned.get("control") not in groups:
            self.add_error("control", "Контроль должен быть в перечне групп.")
        cleaned["traffic"] = groups
        return cleaned

    def save(self, commit=True):
        self.instance.traffic = self.cleaned_data["traffic"]
        return super().save(commit)


class MetricForm(forms.ModelForm):
    kind = forms.ChoiceField(label="Тип расчёта", choices=KINDS.items())
    role = forms.ChoiceField(label="Роль", choices=ROLES.items())
    event_list = forms.CharField(label="Имя события или последовательность через запятую", max_length=570)
    direction = forms.ChoiceField(label="Желаемое направление", choices=(("higher", "Больше — лучше"), ("lower", "Меньше — лучше")))

    class Meta:
        model = Metric
        fields = ["title", "kind", "role", "window", "delay", "direction", "tolerance"]
        labels = {"title": "Название", "window": "Конец окна (час от попадания в тест)",
                  "delay": "Начало окна (час от попадания в тест)", "tolerance": "Допустимое ухудшение защитной метрики"}
        help_texts = {"tolerance": "Для доли 0,02 означает 2 п.п. Для денег и количества — в единицах метрики."}

    def __init__(self, *args, experiment, **kwargs):
        super().__init__(*args, **kwargs)
        self.experiment = experiment
        self.fields["window"].widget.attrs.update(min=1, max=720)
        self.fields["delay"].widget.attrs.update(min=0, max=719)
        self.fields["tolerance"].widget.attrs.update(min=0, step="any")
        if experiment.data_through:
            self.fields["role"].choices = [("explore", ROLES["explore"])]
            self.fields["role"].initial = "explore"

    def clean(self):
        cleaned = super().clean()
        names = [name.strip() for name in cleaned.get("event_list", "").split(",")]
        kind, window, delay, role = (cleaned.get(k) for k in ("kind", "window", "delay", "role"))
        if not all(EVENT_NAME.fullmatch(x) for x in names) or (kind == "funnel" and not 2 <= len(names) <= 7) or (kind != "funnel" and len(names) != 1):
            self.add_error("event_list", "Нужно одно событие, а для воронки — от двух до семи шагов.")
        if window is not None and delay is not None and not 0 <= delay < window <= 720:
            self.add_error("window", "Окно должно быть положительным и не больше 720 часов.")
        tolerance = cleaned.get("tolerance")
        if tolerance is not None and not 0 <= tolerance <= 1e12:
            self.add_error("tolerance", "Укажите конечное неотрицательное число.")
        elif tolerance is not None and tolerance > 1 and kind in {"conversion", "retention", "funnel"}:
            self.add_error("tolerance", "Для доли используйте величину от 0 до 1.")
        if role == "primary" and self.experiment.metrics.filter(role="primary").exists():
            self.add_error("role", "Главную метрику уже выбрали.")
        cleaned["events"] = names
        return cleaned


class PlanForm(forms.Form):
    baseline = forms.FloatField(label="Исходная конверсия, %", initial=12, min_value=0.01, max_value=99.99)
    min_effect = forms.FloatField(label="Эффект, который хотим заметить, п.п.", initial=2, min_value=0.01, max_value=99.98)
    daily_users = forms.IntegerField(label="Участников в день (всего)", initial=600, min_value=1, max_value=100000000)
    power = forms.TypedChoiceField(label="Статистическая мощность", choices=((0.8, "80%"), (0.9, "90%")), coerce=float, initial=0.8)
    variants = forms.IntegerField(label="Количество тестовых вариантов без контроля", initial=1, min_value=1, max_value=3)
    window = forms.IntegerField(label="Окно метрики после попадания в тест, ч", initial=48, min_value=1, max_value=720)
