-- Every tasting that counts, with the wine it was of.
-- The wine is the one the bottle is known to hold now, so correcting a bottle corrects its notes. A wine that was never
-- in the cellar is named by the note itself.
-- Left out are the notes that were taken back, and those about a bottle that is not on record (mart_review_queue asks
-- about them) or was entered by mistake.
with first_lines as (
    select
        note_id,
        min(recorded_at) as noted_at
    from {{ staged('raw_tasting_notes') }}
    group by note_id
)

select
    n.note_id,
    n.bottle_id,
    n.opened_at,
    n.photo_sha256,
    n.acidity,
    n.minerality,
    n.tannin,
    n.oak_perception,
    n.finish_length,
    n.personal_score_10,
    n.note_text,
    n.would_rebuy,
    n.paired_dish,
    n.own_bottle,
    n.venue,
    n.menu_price_usd,
    n.menu_price_for,
    coalesce(b.wine_id, n.wine_id) as wine_id,
    coalesce(w.display_name, b.wine_id, n.wine_id) as display_name,
    coalesce({{ said_of_the_fault("s.noted_at", "f") }}, false) as is_faulty
from {{ ref('raw_tasting_notes') }} as n
left join {{ ref('int_bottles') }} as b on n.bottle_id = b.bottle_id
left join first_lines as s on n.note_id = s.note_id
left join {{ ref('int_faulty_bottles') }} as f on n.bottle_id = f.bottle_id
left join {{ ref('int_wine_enriched') }} as w on w.wine_id = coalesce(b.wine_id, n.wine_id)
where {{ stands("n") }} and (n.bottle_id is null or b.bottle_id is not null)
