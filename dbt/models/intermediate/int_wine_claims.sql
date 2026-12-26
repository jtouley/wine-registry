-- What is stated about each wine. For each field the strongest line that states it wins (int_wine_statements).
-- A wine that only the event log knows is here too, with nothing stated. One that is known only from bottles entered by
-- mistake, or from tastings that were taken back, is not.
{% set fields = [
    "producer", "cuvee", "appellation_label", "classification", "region_label", "country_label", "importer", "barcode",
    "window_override_reason",
    "colour", "sweetness", "is_sparkling", "abv", "oak_regime", "soil",
    "acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice",
    "serve_temp_min_c", "serve_temp_max_c", "decant_minutes",
] %}
with merged as (
    select
        wine_id,
        {% for field in fields %}
        arg_min({{ field }}, (strength, {{ field }})) as {{ field }},
        {% endfor %}
        -- Which facts only reference data gives. A page goes before those (int_wine_facts).
        list_filter([
            {% for fact in ["appellation_label", "region_label", "country_label", "colour", "abv"] %}
            case
                when
                    arg_min(is_weaker_than_a_page, (strength, is_weaker_than_a_page))
                    filter (where {{ fact }} is not null)
                    then '{{ fact }}'
            end{{ "," if not loop.last }}
            {% endfor %}
        ], lambda fact: fact is not null) as only_in_reference_data,
        arg_min(vintage, (strength, vintage)) as stated_vintage,
        min(strength) filter (where vintage is not null) as vintage_strength,
        case
            when arg_min(is_nv, (strength, is_nv)) then min(strength) filter (where is_nv is not null)
        end as nv_strength,
        case
            when arg_min(no_year_on_label, (strength, no_year_on_label))
                then min(strength) filter (where no_year_on_label is not null)
        end as no_year_strength,
        arg_min(peak_start, (strength, peak_start)) as stated_peak_start,
        min(strength) filter (where peak_start is not null) as start_strength,
        arg_min(peak_end, (strength, peak_end)) as stated_peak_end,
        min(strength) filter (where peak_end is not null) as end_strength
    from {{ ref('int_wine_statements') }}
    group by wine_id
)

select
    m.wine_id,
    {% for field in fields %}
    m.{{ field }},
    {% endfor %}
    m.only_in_reference_data,
    -- A vintage, "non-vintage" and "the label states no year" exclude each other: the strongest statement stands.
    case least(m.vintage_strength, m.nv_strength, m.no_year_strength)
        when m.vintage_strength then 'stated'
        when m.nv_strength then 'non_vintage'
        when m.no_year_strength then 'not_on_label'
        else 'unknown'
    end as vintage_status,
    case when vintage_status = 'stated' then m.stated_vintage end as vintage,
    m.stated_peak_start,
    m.stated_peak_end,
    -- Lines that are sound one by one can still give a peak before the vintage, or one that ends before it starts. The
    -- stronger year stands; mart_review_queue names the one left out.
    case
        when m.stated_peak_start >= coalesce(vintage, m.stated_peak_start) then m.stated_peak_start
    end as possible_start,
    case
        when m.stated_peak_end >= coalesce(vintage, m.stated_peak_end) then m.stated_peak_end
    end as possible_end,
    coalesce(possible_start > possible_end, false) as is_impossible,
    case when not (is_impossible and m.start_strength > m.end_strength) then possible_start end as peak_start,
    case when not (is_impossible and m.end_strength > m.start_strength) then possible_end end as peak_end,
    b.grapes,
    b.grape_shares
from merged as m
left join {{ ref('int_wine_blends') }} as b on m.wine_id = b.wine_id
union all by name
select
    e.wine_id,
    'unknown' as vintage_status
from {{ ref('int_bottle_events') }} as e
where
    e.wine_id is not null
    and not exists (select 1 from {{ ref('int_wine_statements') }} as s where s.wine_id = e.wine_id)
group by e.wine_id
