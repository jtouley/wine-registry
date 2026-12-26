-- The event log replayed: the state of each bottle after each of its events. The slot and the temperature are those of the
-- place where the bottle stood when they were said: they do not follow it to another storage unit, nor into its first one.
-- A bottle without a temperature of its own is as cold as its unit, and where the owner stated neither, one is assumed.
-- A bottle that never arrived has no place.
with stays as (
    select
        *,
        status in ('cancelled', 'arrived_broken') as came_to_nothing,
        came_to_nothing or status = 'on_order' as never_here,
        count(*) filter (where changes_place) over (partition by bottle_id order by event_seq) as stay
    from {{ ref('int_bottle_carried') }}
)

select
    b.event_id,
    b.bottle_id,
    b.event_seq,
    b.event_type,
    b.occurred_at,
    b.order_id,
    b.wine_id,
    b.photo_sha256,
    case when not b.never_here then b.storage_unit end as storage_unit,
    case when not b.never_here then u.storage_name end as storage_name,
    case
        when not b.never_here
            then
                coalesce(
                    last_value(b.storage_temp_c ignore nulls) over this_stay,
                    u.storage_temp_c,
                    cast({{ var("default_storage_temp_c") }} as double)
                )
    end as storage_temp_c,
    case
        when b.never_here then null
        when last_value(b.storage_temp_c ignore nulls) over this_stay is not null then 'bottle'
        when u.storage_temp_c is not null then 'storage_unit'
        else 'assumed'
    end as storage_temp_basis,
    case when not b.never_here then last_value(b.rack_slot ignore nulls) over this_stay end as rack_slot,
    b.merchant,
    b.purchase_price_usd,
    b.shipping_usd,
    b.duties_usd,
    b.purchase_date,
    b.expected_arrival,
    b.provenance_risk,
    b.prior_status,
    b.status,
    b.is_current,
    b.came_to_nothing,
    b.never_here,
    b.first_opened_at,
    b.last_opened_at
from stays as b
left join {{ ref('int_storage_units') }} as u on b.storage_unit = u.storage_unit
window
    this_stay as (
        partition by b.bottle_id, b.stay
        order by b.event_seq
        rows between unbounded preceding and current row
    )
