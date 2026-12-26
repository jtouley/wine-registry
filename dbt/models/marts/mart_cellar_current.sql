{% set year = "year(date '" ~ var("as_of") ~ "')" %}
select
    b.bottle_id,
    b.wine_id,
    w.display_name,
    w.producer,
    w.cuvee,
    w.vintage,
    w.colour,
    w.is_sparkling,
    w.country,
    w.region,
    w.region_label,
    coalesce(w.appellation_name, w.appellation_label) as appellation,
    w.hierarchy,
    w.grapes,
    w.usual_grapes,
    w.grapes_basis,
    w.unknown_grapes,
    coalesce(w.facts_from_the_web, []) as facts_from_the_web,
    b.status,
    b.storage_unit,
    u.storage_name,
    b.rack_slot,
    b.storage_temp_c,
    b.storage_temp_basis,
    b.merchant,
    b.purchase_price_usd,
    b.shipping_usd,
    b.duties_usd,
    b.purchase_date,
    v.price_usd as market_price_usd,
    v.rating as vivino_rating,
    b.photo_sha256,
    b.provenance_risk,
    d.drink_from,
    d.peak_start,
    d.peak_end,
    d.drink_by,
    d.window_source,
    d.drink_from_is_estimate,
    d.peak_start_is_estimate,
    d.peak_end_is_estimate,
    d.drink_by_is_estimate,
    d.computed_peak_start,
    d.computed_peak_end,
    d.window_override_reason,
    case
        when {{ year }} > d.drink_by then 'PAST_PEAK'
        when b.provenance_risk = 'retail_warm_shelf' then 'DRINK_SOON'
        when {{ year }} < d.drink_from then 'HOLD'
        when {{ year }} < d.peak_start then 'EARLY_WINDOW'
        when {{ year }} <= d.peak_end then 'PEAK'
        when {{ year }} <= d.drink_by then 'DRINK_SOON'
    end as drink_status,
    w.colour_basis,
    w.sweetness,
    w.abv,
    w.classification,
    {% for axis in axes() %}
    w.{{ axis }},
    {% endfor %}
    w.structure_basis,
    w.stated_axes,
    q.questions <> [] as needs_review,
    date '{{ var("as_of") }}' as as_of
from {{ ref('int_bottles') }} as b
left join {{ ref('int_wine_enriched') }} as w on b.wine_id = w.wine_id
left join {{ ref('int_wine_gaps') }} as q on b.wine_id = q.wine_id
left join {{ ref('int_drink_windows') }} as d on b.wine_id = d.wine_id
left join {{ ref('int_vivino_matches') }} as v on b.wine_id = v.wine_id
left join {{ ref('int_storage_units') }} as u on b.storage_unit = u.storage_unit
where b.status in ('in_cellar', 'opened')
