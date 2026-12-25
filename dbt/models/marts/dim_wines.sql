-- The wines whose appellation resolved; the others wait in mart_review_queue.
select
    w.wine_id,
    w.display_name,
    coalesce(w.producer, 'Unknown producer') as producer,
    w.cuvee,
    w.vintage,
    w.vintage_status = 'non_vintage' as is_nv,
    w.vintage_status,
    w.colour,
    w.sweetness,
    w.is_sparkling,
    w.appellation_id,
    w.appellation_label,
    w.classification,
    w.country,
    w.region,
    w.grapes,
    w.grapes_basis,
    w.soils,
    w.oak_regime,
    w.abv,
    w.importer,
    w.barcode,
    {% for axis in axes() %}
    w.{{ axis }},
    {% endfor %}
    w.structure_basis,
    d.drink_from,
    d.peak_start,
    d.peak_end,
    d.drink_by,
    d.window_source,
    d.computed_peak_start,
    d.computed_peak_end,
    d.vintage_shift_years,
    d.window_note,
    w.serve_temp_min_c,
    w.serve_temp_max_c,
    w.decant_minutes,
    w.glass
from {{ ref('int_wine_enriched') }} as w
inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
where w.appellation_id is not null
