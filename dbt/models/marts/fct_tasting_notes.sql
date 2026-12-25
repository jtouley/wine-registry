-- The wine is the one the bottle is known to hold now, so correcting a bottle corrects its notes. A wine that was never
-- in the cellar is named by the note itself.
-- Left out are the notes that were taken back, and those about a bottle that is not on record (mart_review_queue asks
-- about them) or was entered by mistake.
select
    n.* exclude (recorded_at, wine_id, photo_label, taken_back),
    coalesce(b.wine_id, n.wine_id) as wine_id,
    coalesce(w.display_name, b.wine_id, n.wine_id) as display_name,
    coalesce(b.status in ('corked', 'flawed_premox', 'flawed_other'), false) as is_faulty
from {{ ref('raw_tasting_notes') }} as n
left join {{ ref('int_bottle_states') }} as b on b.bottle_id = n.bottle_id and b.is_current
left join {{ ref('int_wine_enriched') }} as w on w.wine_id = coalesce(b.wine_id, n.wine_id)
where n.taken_back is not true and (n.bottle_id is null or b.bottle_id is not null)
