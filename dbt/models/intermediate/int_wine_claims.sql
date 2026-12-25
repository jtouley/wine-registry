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

-- The grapes that each line names, by id in the ontology, else by normalised name.
named_grapes as (
    select r.wine_id, r.strength, r.recorded_at, r.name, r.place, r.grape_shares[r.place] as share,
        coalesce(g.grape_id, {{ normalise("r.name") }}) as grape
    from (select *, unnest(grapes) as name, generate_subscripts(grapes, 1) as place from ranked) as r
    left join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("r.name") }}
),

blends as (
    select wine_id, strength, recorded_at, list(grape order by place) as named, count(share) > 0 as has_shares
    from named_grapes
    group by all
),

-- The strongest line counts, with its shares. When it states none, names and shares are those of the strongest line that
-- does and names all of its grapes: one written later, or one that names no other grape. Never shares alone: they belong
-- to the names beside them.
counted as (
    select b.wine_id, b.named, b.strength, min(s.strength) as with_shares
    from (select * from blends qualify strength = min(strength) over (partition by wine_id)) as b
    left join blends as s
        on s.wine_id = b.wine_id and not b.has_shares and s.has_shares and list_has_all(s.named, b.named)
        and (s.recorded_at > b.recorded_at or list_has_all(b.named, s.named))
    group by all
),

-- They come in the order of the line that counts, and what only the other one names comes last: a label that adds the
-- shares doesn't say which grape is the main one. wines.merged in Python has the same rule.
made_of as (
    select
        wine_id,
        list(name order by first_place nulls last, place) as grapes,
        case when count(share) > 0 then list(share order by first_place nulls last, place) end as grape_shares
    from (
        select n.*, case when c.with_shares is not null then list_position(c.named, n.grape) end as first_place
        from counted as c
        inner join named_grapes as n on n.wine_id = c.wine_id and n.strength = coalesce(c.with_shares, c.strength)
    )
    group by wine_id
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
        -- Which facts only reference data gives. A page goes before those (int_wine_facts).
        list_filter([
            {% for fact in ["appellation_label", "region_label", "country_label", "colour", "abv"] %}
            case
                when list_contains({{ var("web_facts")["weaker_than_a_page"] }}, arg_min(source, strength) filter (where {{ fact }} is not null))
                    then '{{ fact }}'
            end{{ "," if not loop.last }}
            {% endfor %}
        ], lambda fact: fact is not null) as only_in_reference_data,
        -- The photo that the cuvée was read on, when no one stronger states it. It may show only a part of the name.
        case
            when arg_min(source, strength) filter (where {{ clean("cuvee") }} is not null) = 'extraction'
                then arg_min(coalesce(photo_sha256, ''), strength) filter (where {{ clean("cuvee") }} is not null)
        end as cuvee_photo,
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
        p.* exclude (start_strength, end_strength, possible_start, possible_end),
        m.grapes,
        m.grape_shares,
        case when possible_start > possible_end and start_strength > end_strength then null else possible_start end as peak_start,
        case when possible_start > possible_end and end_strength > start_strength then null else possible_end end as peak_end
    from possible as p
    left join made_of as m on m.wine_id = p.wine_id
)

select * from settled
union all by name
select distinct wine_id, 'unknown' as vintage_status
from {{ ref('int_bottle_events') }}
where wine_id is not null and wine_id not in (select wine_id from merged)
