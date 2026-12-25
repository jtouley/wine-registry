-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(event_id as VARCHAR) as event_id,
    cast(bottle_id as VARCHAR) as bottle_id,
    cast(wine_id as VARCHAR) as wine_id,
    cast(event_type as VARCHAR) as event_type,
    cast(occurred_at as TIMESTAMP) as occurred_at,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(order_id as VARCHAR) as order_id,
    cast(photo_sha256 as VARCHAR) as photo_sha256,
    cast(photo_label as INTEGER) as photo_label,
    cast(storage_unit as VARCHAR) as storage_unit,
    cast(storage_temp_c as DOUBLE) as storage_temp_c,
    cast(rack_slot as VARCHAR) as rack_slot,
    cast(merchant as VARCHAR) as merchant,
    cast(purchase_price_usd as DOUBLE) as purchase_price_usd,
    cast(shipping_usd as DOUBLE) as shipping_usd,
    cast(duties_usd as DOUBLE) as duties_usd,
    cast(purchase_date as DATE) as purchase_date,
    cast(expected_arrival as VARCHAR) as expected_arrival,
    cast(provenance_risk as VARCHAR) as provenance_risk,
    cast(note as VARCHAR) as note
from {{ staged('raw_bottle_events') }}
qualify row_number() over (partition by event_id order by recorded_at desc) = 1
