-- The event log replayed: the state of each bottle after each of its events. A field an event leaves out keeps its
-- value, except that the slot and the temperature are those of the place where the bottle stood when they were said: they
-- do not follow it to another storage unit, nor into its first one. A bottle without a temperature of its own is as cold
-- as its unit, and where the owner stated neither, one is assumed.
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
        count(*) filter (where storage_unit is distinct from prior_unit) over (partition by bottle_id order by event_seq) as stay
    from placed
),

kept as (
    select
        * replace (
            last_value(storage_temp_c ignore nulls) over this_stay as storage_temp_c,
            last_value(rack_slot ignore nulls) over this_stay as rack_slot
        )
    from stays
    window this_stay as (partition by bottle_id, stay order by event_seq rows between unbounded preceding and current row)
)

select
    b.event_id,
    b.bottle_id,
    b.event_seq,
    b.event_type,
    b.occurred_at,
    b.recorded_at,
    b.order_id,
    b.wine_id,
    b.photo_sha256,
    case when not {{ never_here("b.status") }} then b.storage_unit end as storage_unit,
    case
        when not {{ never_here("b.status") }}
            then coalesce(b.storage_temp_c, u.storage_temp_c, {{ var("default_storage_temp_c") }})
    end::double as storage_temp_c,
    case
        when {{ never_here("b.status") }} then null
        when b.storage_temp_c is not null then 'bottle'
        when u.storage_temp_c is not null then 'storage_unit'
        else 'assumed'
    end as storage_temp_basis,
    case when not {{ never_here("b.status") }} then b.rack_slot end as rack_slot,
    b.merchant,
    b.purchase_price_usd,
    b.shipping_usd,
    b.duties_usd,
    b.purchase_date,
    b.expected_arrival,
    b.provenance_risk,
    b.prior_status,
    b.status,
    b.is_current
from kept as b
left join {{ ref('int_storage_units') }} as u on u.storage_unit = b.storage_unit
