-- What is stated about each wine. For each field the strongest source that states it wins, then its latest line.
-- A wine that only the event log knows is here too, with nothing stated.
{% set text_fields = [
    "producer", "cuvee", "appellation_label", "classification", "region_label", "country_label", "importer", "barcode",
    "window_override_reason",
] %}
{% set fields = [
    "colour", "sweetness", "is_sparkling", "abv", "oak_regime", "soil",
    "acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice",
    "peak_start", "peak_end", "serve_temp_min_c", "serve_temp_max_c", "decant_minutes",
] %}
with ranked as (
    select
        *,
        row_number() over (
            partition by wine_id
            order by list_position({{ var("sources") }}, source), recorded_at desc, record_id
        ) as strength
    from {{ ref('raw_wine_records') }}
),

merged as (
    select
        wine_id,
        {% for field in text_fields %}
        arg_min({{ clean(field) }}, strength) as {{ field }},
        {% endfor %}
        {% for field in fields %}
        arg_min({{ field }}, strength) as {{ field }},
        {% endfor %}
        arg_min(nullif(grapes, []), strength) as grapes,
        arg_min(vintage, strength) as stated_vintage,
        min(strength) filter (where vintage is not null) as vintage_strength,
        arg_min(is_nv, strength) as stated_nv,
        min(strength) filter (where is_nv is not null) as nv_strength
    from ranked
    group by wine_id
),

-- A vintage and "non-vintage" contradict each other: the stronger statement stands.
dated as (
    select
        * exclude (stated_vintage, vintage_strength, stated_nv, nv_strength),
        case
            when stated_nv and coalesce(nv_strength < vintage_strength, true) then 'non_vintage'
            when stated_vintage is not null then 'stated'
            else 'unknown'
        end as vintage_status,
        case when vintage_status = 'stated' then stated_vintage end as vintage
    from merged
)

select * from dated
union all by name
select distinct wine_id, 'unknown' as vintage_status
from {{ ref('raw_bottle_events') }}
where wine_id is not null and wine_id not in (select wine_id from merged)
