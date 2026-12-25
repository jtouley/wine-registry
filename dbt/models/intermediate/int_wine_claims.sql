-- What is stated about each wine. For each field the strongest source that states it wins, then its latest line.
-- A wine that only the event log knows is here too, with nothing stated. One that is known only from bottles entered by
-- mistake, or from tastings that were taken back, is not.
{% set text_fields = [
    "producer", "cuvee", "appellation_label", "classification", "region_label", "country_label", "importer", "barcode",
    "window_override_reason",
] %}
{% set fields = [
    "colour", "sweetness", "is_sparkling", "abv", "oak_regime", "soil",
    "acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice",
    "serve_temp_min_c", "serve_temp_max_c", "decant_minutes",
] %}
with named as (
    select wine_id, bottle_id in (select bottle_id from {{ ref('int_bottle_events') }}) as counts
    from {{ ref('raw_bottle_events') }}
    where wine_id is not null
    union all
    select wine_id, taken_back is not true as counts from {{ ref('raw_tasting_notes') }} where wine_id is not null
),

mistaken as (
    select wine_id from named group by wine_id having not bool_or(counts)
),

ranked as (
    select
        -- A photo that shows no sign of a sparkling wine does not say that the wine is still.
        * replace (case when is_sparkling or source <> 'extraction' then is_sparkling end as is_sparkling),
        row_number() over (
            partition by wine_id
            order by list_position({{ var("sources") }}, source), recorded_at desc, record_id
        ) as strength
    from {{ ref('raw_wine_records') }}
    where wine_id not in (select wine_id from mistaken)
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
        -- The shares are those of the line whose grapes count.
        arg_min({'names': grapes, 'shares': grape_shares}, strength) filter (where grapes <> []) as made_of,
        arg_min(vintage, strength) as stated_vintage,
        min(strength) filter (where vintage is not null) as vintage_strength,
        case when arg_min(is_nv, strength) then min(strength) filter (where is_nv is not null) end as nv_strength,
        case when arg_min(no_year_on_label, strength) then min(strength) filter (where no_year_on_label is not null) end
            as no_year_strength,
        arg_min(peak_start, strength) as stated_peak_start,
        min(strength) filter (where peak_start is not null) as start_strength,
        arg_min(peak_end, strength) as stated_peak_end,
        min(strength) filter (where peak_end is not null) as end_strength
    from ranked
    group by wine_id
),

-- A vintage, "non-vintage" and "the label states no year" exclude each other: the strongest statement stands.
dated as (
    select
        * exclude (stated_vintage, vintage_strength, nv_strength, no_year_strength),
        case least(vintage_strength, nv_strength, no_year_strength)
            when vintage_strength then 'stated'
            when nv_strength then 'non_vintage'
            when no_year_strength then 'not_on_label'
            else 'unknown'
        end as vintage_status,
        case when vintage_status = 'stated' then stated_vintage end as vintage
    from merged
),

-- Lines that are sound one by one can still give a peak before the vintage, or one that ends before it starts. The
-- stronger year stands; mart_review_queue names the one left out.
possible as (
    select
        *,
        case when stated_peak_start < vintage then null else stated_peak_start end as possible_start,
        case when stated_peak_end < vintage then null else stated_peak_end end as possible_end
    from dated
),

settled as (
    select
        * exclude (start_strength, end_strength, possible_start, possible_end, made_of),
        made_of.names as grapes,
        made_of.shares as grape_shares,
        case when possible_start > possible_end and start_strength > end_strength then null else possible_start end as peak_start,
        case when possible_start > possible_end and end_strength > start_strength then null else possible_end end as peak_end
    from possible
)

select * from settled
union all by name
select distinct wine_id, 'unknown' as vintage_status
from {{ ref('int_bottle_events') }}
where wine_id is not null and wine_id not in (select wine_id from merged)
