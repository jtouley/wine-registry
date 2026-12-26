-- The event log in the order in which things happened to each bottle. ingest/change.py orders it alike.
-- A bottle is acquired first, whatever the dates say. One that was ordered is ordered first, and what became of the
-- order comes second: an arrival counts before a cancellation, since a bottle that somebody had in hand did come.
-- A bottle that was entered by mistake never was one: nothing of it is here, nor in any table made from this one.
select
    e.event_id,
    e.bottle_id,
    e.wine_id,
    e.event_type,
    e.occurred_at,
    e.recorded_at,
    e.order_id,
    e.photo_sha256,
    e.storage_unit,
    e.storage_temp_c,
    e.rack_slot,
    e.merchant,
    e.purchase_price_usd,
    e.shipping_usd,
    e.duties_usd,
    e.purchase_date,
    e.expected_arrival,
    e.provenance_risk,
    e.event_type in ('consumed', 'gifted', 'corked', 'flawed_premox', 'flawed_other') as is_the_end,
    e.event_type in ('acquired', 'arrived_broken', 'cancelled') as settles_an_order,
    -- Events written together can share a time: a bottle is then drunk last.
    cast(row_number() over (
        partition by e.bottle_id
        order by
            case e.event_type
                when 'ordered' then 1
                when 'acquired' then 2
                when 'arrived_broken' then 3
                when 'cancelled' then 4
                else 5
            end,
            -- Without a date an opening comes first and an end last, so that neither contradicts a date on record.
            is_the_end and e.occurred_at is null,
            e.occurred_at nulls first,
            case e.event_type when 'moved' then 1 when 'corrected' then 1 when 'opened' then 2 else 3 end,
            e.recorded_at,
            e.event_id
    ) as integer) as place
from {{ ref('raw_bottle_events') }} as e
where not exists (select 1 from {{ ref('int_mistaken_bottles') }} as m where m.bottle_id = e.bottle_id)
