-- The event log replayed: the state of each bottle after each of its events. A field an event leaves out keeps its
-- value, except that the slot and the temperature of one storage unit do not follow the bottle to another.
-- Events that cannot have happened are left out (int_bottle_events). A bottle that never arrived has no place.
with ordered as (
    select
        *,
        row_number() over (partition by bottle_id order by place)::integer as event_seq,
        case
            when event_type = 'ordered' then 'on_order'
            when event_type = 'acquired' then 'in_cellar'
            when event_type not in ('moved', 'corrected') then event_type
        end as new_status
    from {{ ref('int_bottle_events') }}
    where is_possible
),

carried as (
    select
        * replace (
            {% for field in [
                "wine_id", "order_id", "photo_sha256", "storage_unit", "merchant", "purchase_price_usd", "shipping_usd", "duties_usd",
                "purchase_date", "expected_arrival", "provenance_risk",
            ] %}
            last_value({{ field }} ignore nulls) over so_far as {{ field }}{{ "," if not loop.last }}
            {% endfor %}
        ),
        last_value(new_status ignore nulls) over so_far as status
    from ordered
    window so_far as (partition by bottle_id order by event_seq rows between unbounded preceding and current row)
),

placed as (
    select
        *,
        lag(status) over in_order as prior_status,
        lag(storage_unit) over in_order as prior_unit,
        event_seq = max(event_seq) over (partition by bottle_id) as is_current
    from carried
    window in_order as (partition by bottle_id order by event_seq)
),

stays as (
    select
        *,
        count(*) filter (where prior_unit <> storage_unit) over (partition by bottle_id order by event_seq) as stay
    from placed
)

select
    event_id,
    bottle_id,
    event_seq,
    event_type,
    occurred_at,
    order_id,
    wine_id,
    photo_sha256,
    case when not {{ never_here("status") }} then storage_unit end as storage_unit,
    case
        when not {{ never_here("status") }}
            then coalesce(last_value(storage_temp_c ignore nulls) over this_stay, {{ var("default_storage_temp_c") }})
    end::double as storage_temp_c,
    case when not {{ never_here("status") }} then last_value(rack_slot ignore nulls) over this_stay end as rack_slot,
    merchant,
    purchase_price_usd,
    shipping_usd,
    duties_usd,
    purchase_date,
    expected_arrival,
    provenance_risk,
    prior_status,
    status,
    is_current
from stays
window this_stay as (partition by bottle_id, stay order by event_seq rows between unbounded preceding and current row)
