-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(note_id as VARCHAR) as note_id,
    cast(bottle_id as VARCHAR) as bottle_id,
    cast(wine_id as VARCHAR) as wine_id,
    cast(opened_at as TIMESTAMP) as opened_at,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(photo_sha256 as VARCHAR) as photo_sha256,
    cast(photo_label as INTEGER) as photo_label,
    cast(acidity as DOUBLE) as acidity,
    cast(minerality as DOUBLE) as minerality,
    cast(tannin as DOUBLE) as tannin,
    cast(oak_perception as DOUBLE) as oak_perception,
    cast(finish_length as DOUBLE) as finish_length,
    cast(personal_score_10 as DOUBLE) as personal_score_10,
    cast(note_text as VARCHAR) as note_text,
    cast(would_rebuy as BOOLEAN) as would_rebuy,
    cast(paired_dish as VARCHAR) as paired_dish,
    cast(own_bottle as BOOLEAN) as own_bottle,
    cast(venue as VARCHAR) as venue,
    cast(menu_price_usd as DOUBLE) as menu_price_usd,
    cast(menu_price_for as VARCHAR) as menu_price_for,
    cast(taken_back as BOOLEAN) as taken_back
from {{ staged('raw_tasting_notes') }}
qualify row_number() over (partition by note_id order by recorded_at desc) = 1
