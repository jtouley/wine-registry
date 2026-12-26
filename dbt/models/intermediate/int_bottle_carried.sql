-- What was known of each bottle after each event that can have happened (int_bottle_events). A field that an event leaves
-- out keeps its value. The temperature and the slot are here as the event states them: they belong to the place where the
-- bottle stood, and int_bottle_states carries them no further.
{% set fields = [
    "wine_id", "order_id", "photo_sha256", "storage_unit", "merchant", "purchase_price_usd", "shipping_usd", "duties_usd",
    "purchase_date", "expected_arrival", "provenance_risk",
] %}
with carried as (
    select
        event_id,
        bottle_id,
        event_type,
        occurred_at,
        storage_temp_c,
        rack_slot,
        {% for field in fields %}
        last_value({{ field }} ignore nulls) over so_far as {{ field }},
        {% endfor %}
        last_value(
            case
                when event_type = 'ordered' then 'on_order'
                when event_type = 'acquired' then 'in_cellar'
                when event_type not in ('moved', 'corrected') then event_type
            end
            ignore nulls
        ) over so_far as status,
        min(occurred_at) filter (where event_type = 'opened') over so_far as first_opened_at,
        max(occurred_at) filter (where event_type = 'opened') over so_far as last_opened_at,
        cast(row_number() over (partition by bottle_id order by place) as integer) as event_seq
    from {{ ref('int_bottle_events') }}
    where is_possible
    window so_far as (partition by bottle_id order by place rows between unbounded preceding and current row)
)

select
    event_id,
    bottle_id,
    event_seq,
    event_type,
    occurred_at,
    storage_temp_c,
    rack_slot,
    {% for field in fields %}
    {{ field }},
    {% endfor %}
    first_opened_at,
    last_opened_at,
    status,
    lag(status) over in_order as prior_status,
    storage_unit is distinct from lag(storage_unit) over in_order as changes_place,
    lead(event_id) over in_order is null as is_current
from carried
window in_order as (partition by bottle_id order by event_seq)
