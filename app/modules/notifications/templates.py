"""Localized notification and email texts (SRS 7: Kazakh, Russian, English)."""

from app.models import Locale

# type -> locale -> (title, body). Bodies are str.format templates.
TEMPLATES: dict[str, dict[str, tuple[str, str]]] = {
    "verify_email": {
        "en": (
            "Confirm your BiletFlow email",
            "Hello {name},\n\nConfirm your email address: {link}",
        ),
        "ru": (
            "Подтвердите email в BiletFlow",
            "Здравствуйте, {name}!\n\nПодтвердите адрес электронной почты: {link}",
        ),
        "kk": (
            "BiletFlow email-ді растаңыз",
            "Сәлеметсіз бе, {name}!\n\nЭлектрондық пошта мекенжайын растаңыз: {link}",
        ),
    },
    "password_reset": {
        "en": (
            "Reset your BiletFlow password",
            "Use this link to set a new password: {link}\n\nIgnore this email if you did not ask for it.",
        ),
        "ru": (
            "Сброс пароля BiletFlow",
            "Перейдите по ссылке, чтобы задать новый пароль: {link}\n\nЕсли вы не запрашивали сброс, проигнорируйте это письмо.",
        ),
        "kk": (
            "BiletFlow құпиясөзін қалпына келтіру",
            "Жаңа құпиясөз орнату үшін сілтемеге өтіңіз: {link}\n\nЕгер сіз сұрамаған болсаңыз, бұл хатты елемеңіз.",
        ),
    },
    "order_confirmed": {
        "en": (
            "Your tickets for {event}",
            "Your registration for {event} is confirmed. Tickets: {count}. Your tickets are attached and available in your account: {link}",
        ),
        "ru": (
            "Ваши билеты на {event}",
            "Регистрация на {event} подтверждена. Билетов: {count}. Билеты во вложении и в вашем аккаунте: {link}",
        ),
        "kk": (
            "{event} іс-шарасына билеттеріңіз",
            "{event} іс-шарасына тіркелу расталды. Билеттер саны: {count}. Билеттер тіркемеде және аккаунтыңызда: {link}",
        ),
    },
    "order_cancelled": {
        "en": (
            "Registration cancelled: {event}",
            "Your registration for {event} was cancelled and its tickets are no longer valid. {reason}",
        ),
        "ru": (
            "Регистрация отменена: {event}",
            "Ваша регистрация на {event} отменена, билеты больше не действительны. {reason}",
        ),
        "kk": (
            "Тіркелу тоқтатылды: {event}",
            "{event} іс-шарасына тіркелуіңіз тоқтатылды, билеттер енді жарамсыз. {reason}",
        ),
    },
    "payment_failed": {
        "en": (
            "Payment declined: {event}",
            "Your payment of {amount} KZT for {event} was declined. No money was taken and no tickets were issued. Try again before your reservation expires: {link}",
        ),
        "ru": (
            "Платёж отклонён: {event}",
            "Платёж на сумму {amount} KZT за {event} отклонён. Деньги не списаны, билеты не выпущены. Повторите попытку, пока действует бронь: {link}",
        ),
        "kk": (
            "Төлем қабылданбады: {event}",
            "{event} үшін {amount} KZT төлеміңіз қабылданбады. Ақша алынған жоқ, билеттер берілген жоқ. Брондау мерзімі біткенше қайталап көріңіз: {link}",
        ),
    },
    "refund_completed": {
        "en": (
            "Refund completed: {event}",
            "We refunded {amount} KZT for your order for {event}. The tickets in this order are no longer valid. {link}",
        ),
        "ru": (
            "Возврат выполнен: {event}",
            "Мы вернули {amount} KZT за ваш заказ на {event}. Билеты этого заказа больше не действительны. {link}",
        ),
        "kk": (
            "Қайтару орындалды: {event}",
            "{event} іс-шарасына тапсырысыңыз үшін {amount} KZT қайтарылды. Бұл тапсырыстың билеттері енді жарамсыз. {link}",
        ),
    },
    "paid_sales_activated": {
        "en": (
            "Paid sales activated: {event}",
            "Paid tickets for {event} are now on sale. {link}",
        ),
        "ru": (
            "Платные продажи активированы: {event}",
            "Платные билеты на {event} теперь в продаже. {link}",
        ),
        "kk": (
            "Ақылы сату іске қосылды: {event}",
            "{event} іс-шарасының ақылы билеттері енді сатылымда. {link}",
        ),
    },
    "paid_sales_suspended": {
        "en": (
            "Paid sales suspended: {event}",
            "A platform administrator suspended paid ticket sales for {event}. Free tickets stay available. Reason: {reason}",
        ),
        "ru": (
            "Платные продажи приостановлены: {event}",
            "Администратор платформы приостановил продажу платных билетов на {event}. Бесплатные билеты остаются доступны. Причина: {reason}",
        ),
        "kk": (
            "Ақылы сату тоқтатыла тұрды: {event}",
            "Платформа әкімшісі {event} іс-шарасының ақылы билеттерін сатуды тоқтата тұрды. Тегін билеттер қолжетімді. Себебі: {reason}",
        ),
    },
    "payout_account_verified": {
        "en": (
            "Payout account verified",
            "Your payout account at {bank} is verified (simulated for the demonstration). You can now activate paid sales for your events. {link}",
        ),
        "ru": (
            "Счёт для выплат подтверждён",
            "Ваш счёт для выплат в {bank} подтверждён (демонстрационная проверка). Теперь вы можете активировать платные продажи. {link}",
        ),
        "kk": (
            "Төлем шоты расталды",
            "{bank} банкіндегі төлем шотыңыз расталды (демонстрациялық тексеру). Енді ақылы сатуды іске қоса аласыз. {link}",
        ),
    },
    "event_updated": {
        "en": (
            "Event updated: {event}",
            "The organizer changed the details of {event} ({changes}). See the latest information: {link}",
        ),
        "ru": (
            "Событие изменено: {event}",
            "Организатор изменил данные события {event} ({changes}). Актуальная информация: {link}",
        ),
        "kk": (
            "Іс-шара өзгертілді: {event}",
            "Ұйымдастырушы {event} іс-шарасының мәліметтерін өзгертті ({changes}). Өзекті ақпарат: {link}",
        ),
    },
    "event_cancelled": {
        "en": (
            "Event cancelled: {event}",
            "{event} has been cancelled by the organizer. Your tickets are no longer valid. {reason}",
        ),
        "ru": (
            "Событие отменено: {event}",
            "Организатор отменил событие {event}. Ваши билеты больше не действительны. {reason}",
        ),
        "kk": (
            "Іс-шара тоқтатылды: {event}",
            "Ұйымдастырушы {event} іс-шарасын тоқтатты. Билеттеріңіз енді жарамсыз. {reason}",
        ),
    },
    "event_suspended": {
        "en": (
            "Event suspended: {event}",
            "A platform administrator suspended {event}. Registrations are stopped. Reason: {reason}",
        ),
        "ru": (
            "Событие приостановлено: {event}",
            "Администратор платформы приостановил событие {event}. Регистрация остановлена. Причина: {reason}",
        ),
        "kk": (
            "Іс-шара тоқтатыла тұрды: {event}",
            "Платформа әкімшісі {event} іс-шарасын тоқтата тұрды. Тіркелу тоқтатылды. Себебі: {reason}",
        ),
    },
    "support_reply": {
        "en": (
            "New reply: {subject}",
            'There is a new message in your support case "{subject}": {link}',
        ),
        "ru": ("Новый ответ: {subject}", "В обращении «{subject}» новое сообщение: {link}"),
        "kk": ("Жаңа жауап: {subject}", "«{subject}» өтінішінде жаңа хабарлама бар: {link}"),
    },
    "support_assigned": {
        "en": (
            "Support case assigned: {subject}",
            'The support case "{subject}" was assigned to you: {link}',
        ),
        "ru": ("Вам назначено обращение: {subject}", "Вам назначено обращение «{subject}»: {link}"),
        "kk": (
            "Сізге өтініш тағайындалды: {subject}",
            "Сізге «{subject}» өтініші тағайындалды: {link}",
        ),
    },
    "support_status": {
        "en": (
            "Support case updated: {subject}",
            'The status of "{subject}" is now: {status}. {link}',
        ),
        "ru": (
            "Статус обращения изменён: {subject}",
            "Статус обращения «{subject}»: {status}. {link}",
        ),
        "kk": ("Өтініш күйі өзгерді: {subject}", "«{subject}» өтінішінің күйі: {status}. {link}"),
    },
}

CASE_STATUS_LABELS: dict[str, dict[str, str]] = {
    "open": {"en": "Open", "ru": "Открыто", "kk": "Ашық"},
    "in_progress": {"en": "In progress", "ru": "В работе", "kk": "Орындалуда"},
    "waiting_for_customer": {
        "en": "Waiting for customer",
        "ru": "Ожидает ответа клиента",
        "kk": "Клиент жауабын күтуде",
    },
    "resolved": {"en": "Resolved", "ru": "Решено", "kk": "Шешілді"},
}


def render(kind: str, locale: Locale | str, **params: object) -> tuple[str, str]:
    by_locale = TEMPLATES[kind]
    title, body = by_locale.get(str(locale), by_locale["en"])
    return title.format(**params), body.format(**params).strip()
