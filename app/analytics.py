from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Report:
    filename: str
    title: str
    period_label: str
    columns: tuple[tuple[str, str], ...]


LOCATION = (("warehouse", "Склад"), ("store", "Магазин"))
PRODUCT = (("sku", "Артикул"), ("product", "Товар"))
SQL_DIR = Path(__file__).resolve().parents[1] / "db" / "analytics"
REPORTS = {
    1: Report("01_current_stock.sql", "Текущие остатки", "Остатки на момент запроса.",
              LOCATION + PRODUCT + (("qty", "На складе"), ("reserved", "В резерве"), ("available", "Доступно"))),
    2: Report("02_active_shortage.sql", "Активный дефицит", "Период создания запросов на сборку.",
              (("queue_position", "Место в очереди"),) + LOCATION + PRODUCT + (
                  ("id_request", "Запрос"), ("ordered_qty", "Запрошено"), ("reserved_qty", "Резерв"),
                  ("shortage", "Нехватка"), ("wait_hours", "Общее ожидание, ч"))),
    3: Report("03_inbound_schedule.sql", "Ожидаемые и просроченные поставки", "Период ожидаемых дат поставок.",
              (("id_notice", "Поставка"),) + LOCATION + (("supplier_name", "Поставщик"),
                  ("expected_date", "Ожидаемая дата"), ("status", "Состояние"),
                  ("positions", "Позиций"), ("expected_qty", "Ожидается, ед."))),
    4: Report("04_receipt_discrepancies.sql", "Расхождения при приёмке", "Период фактической приёмки.",
              LOCATION + PRODUCT + (("received_lines", "Принято позиций"), ("expected_qty", "Ожидалось"),
                  ("accepted_qty", "Принято"), ("net_difference", "Разница"),
                  ("shortage_qty", "Недостача"), ("surplus_qty", "Излишек"))),
    5: Report("05_shipment_queue.sql", "Очередь резервов для накладных", "Период регистрации инструкций.",
              (("id_instruction", "Инструкция"), ("id_request", "Запрос"), ("instructed_at", "Зарегистрирована"))
              + LOCATION + (("destination", "Конечный пункт"), ("sku", "Артикул"), ("id_reservation", "Резерв"),
                  ("reserved_qty", "В резерве"), ("available_for_instruction", "Всего по инструкции"), ("deadline", "Срок BR‑7"))),
    6: Report("06_shipment_rank.sql", "Рейтинг товаров по отгрузкам", "Период фактических отгрузок.",
              LOCATION + (("place", "Место"),) + PRODUCT + (("shipped_qty", "Отгружено"),)),
    7: Report("07_request_fulfillment.sql", "Эффективность выполнения запросов",
              "Запросы, созданные в периоде. Отгрузки учитываются до конца периода.",
              LOCATION + (("place", "Место по объёму исполнения"), ("requests", "Запросов"),
                  ("ordered_qty", "Запрошено"), ("shipped_qty", "Отгружено"), ("complete_requests", "Выполнено полностью"),
                  ("complete_pct", "Полностью, %"), ("quantity_pct", "По количеству, %"),
                  ("cancelled_reservations", "Отменено резервов"), ("avg_completion_hours", "Среднее выполнение, ч"))),
    8: Report("08_stock_dynamics.sql", "Динамика складских остатков", "Дневные движения и остатки в UTC.",
              (("movement_day", "День UTC"),) + LOCATION + (("opening_qty", "Количество на начало"),
                  ("received_qty", "Поступило"), ("shipped_qty", "Отгружено"), ("adjustment_qty", "Корректировка"),
                  ("opening_reserved", "Резерв на начало"), ("reserved_delta", "Изменение резерва"),
                  ("closing_qty", "Количество на конец"), ("closing_reserved", "Резерв на конец"),
                  ("previous_closing_qty", "Количество на конец пред. дня"),
                  ("previous_received_qty", "Поступило за пред. день"), ("previous_shipped_qty", "Отгружено за пред. день"))),
}


def report_statement(number: int, bounded: bool = False) -> str:
    query = (SQL_DIR / REPORTS[number].filename).read_text(encoding="utf-8").rstrip().removesuffix(";")
    return query + "\nLIMIT %(result_limit)s" if bounded else query
