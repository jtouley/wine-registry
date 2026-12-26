-- What the owner, a label, an order or reference data stated of each wine, one row per line, the strongest line first
-- (strength 1): by who said it, then by when.
{% set texts = [
    "producer", "cuvee", "appellation_label", "classification", "region_label", "country_label", "importer", "barcode",
    "window_override_reason",
] %}
{% set fields = [
    "vintage", "is_nv", "no_year_on_label", "peak_start", "peak_end", "grapes", "grape_shares",
    "colour", "sweetness", "abv", "oak_regime", "soil",
    "acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice",
    "serve_temp_min_c", "serve_temp_max_c", "decant_minutes",
] %}
select
    r.wine_id,
    r.recorded_at,
    row_number() over (partition by r.wine_id order by s.strength asc, r.recorded_at desc, r.record_id asc) as strength,
    s.is_weaker_than_a_page,
    {% for field in texts %}
    {{ clean("r." ~ field) }} as {{ field }},
    {% endfor %}
    {% for field in fields %}
    r.{{ field }},
    {% endfor %}
    -- A photo that shows no sign of a sparkling wine does not say that the wine is still.
    case when r.is_sparkling or r.source <> 'extraction' then r.is_sparkling end as is_sparkling
from {{ ref('raw_wine_records') }} as r
inner join {{ ref('statement_sources') }} as s on r.source = s.source
where not exists (select 1 from {{ ref('int_mistaken_wines') }} as m where m.wine_id = r.wine_id)
