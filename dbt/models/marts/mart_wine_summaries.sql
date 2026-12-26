-- One portrait for each wine on record, here, on order or gone (macros/portrait.sql), with what is usual for its kind.
with blends as (
    select grape_id from {{ staged('ontology_grapes') }} where is_blend
),

-- The appellation a vineyard or a cru lies in: the sources name no finer place, so maker and kind go by it.
appellations as (
    select n.appellation_id, a.hierarchy
    from {{ ref('dim_appellations') }} as n
    inner join {{ ref('dim_appellations') }} as a
        on a.level = 'appellation' and starts_with(n.hierarchy, a.hierarchy || ' → ')
    where n.level in ('climat', 'cru_tier')
),

grape_words as (
    select grape_id, list_distinct(flatten(list({{ words_of("name_norm") }}))) as words
    from {{ staged('ontology_grape_names') }}
    group by grape_id
),

facts as (
    select
        w.wine_id,
        w.producer,
        w.vintage,
        w.colour,
        w.grapes,
        w.grapes[1] as main_grape,
        coalesce(main_grape, case when len(w.usual_grapes) = 1 then w.usual_grapes[1] end) as likely_grape,
        {{ words_of("concat_ws(' ', w.cuvee, w.classification)") }} as name_words,
        {{ words_of("concat_ws(' ', w.appellation_label, w.appellation_name)") }} as place_words,
        coalesce(
            w.hierarchy,
            nullif({{ normalise("coalesce(w.appellation_label, w.region, w.country, '')") }}, '')
        ) as place_key,
        coalesce(p.hierarchy, place_key) as at_place,
        coalesce(n.level = 'country', w.appellation_label is null and w.region is null) as at_country,
        {{ words_of("coalesce(w.producer, '')") }} as producer_words,
        {{ house("coalesce(w.producer, '')") }} as house_words
    from {{ ref('int_wine_enriched') }} as w
    left join {{ ref('dim_appellations') }} as n on n.appellation_id = w.appellation_id
    left join appellations as p on p.appellation_id = w.appellation_id
),

subjects as (
    select
        f.wine_id as subject_id,
        array_to_string(list_sort(coalesce(
            nullif(
                list_filter(f.producer_words, lambda x: not list_contains(
                    {{ var("recommendations")["matching"]["generic_words"] }}, x
                )), []
            ), f.producer_words
        )), ' ') || {{ other_letters("coalesce(f.producer, '')") }} as maker_key,
        {{ designation("f.name_words", "f.producer_words || coalesce(g.words, [])") }} as name,
        {{ designation("f.name_words || f.place_words", "f.producer_words || coalesce(g.words, [])") }} as core,
        {{ house_name("f.house_words") }} as house_name,
        {{ house_kind("f.house_words") }} as house_kind,
        f.place_words,
        f.place_key,
        f.at_place,
        f.at_country,
        f.colour,
        f.grapes,
        case when f.likely_grape not in (select grape_id from blends) then f.likely_grape end as kind_grape,
        f.vintage
    from facts as f
    left join grape_words as g on g.grape_id = f.main_grape
),

page_texts as (
    select finding_id as reference_id, taste_words as note_text
    from {{ ref('mart_wine_descriptions') }}
    where wine_id is not null
),

page_plain as ({{ without("page_texts", var("not_tastes")) }}),

page_notes as ({{ review_words("page_plain", staged('taxonomy_negation')) }}),

page_codes as (
    select reference_id, list(code order by code) as codes
    from ({{ review_codes(
        "page_notes", staged('taxonomy_terms'), staged('taxonomy_words'), staged('taxonomy_negation'), var("page_mentions")
    ) }})
    group by reference_id
),

pages as (
    select
        d.wine_id as subject_id,
        case when d.vintage is not distinct from s.vintage or d.vintage is null then 'year' else 'wine' end as level,
        d.finding_id as source_id,
        d.vintage,
        coalesce(c.codes, []) as codes
    from {{ ref('mart_wine_descriptions') }} as d
    inner join subjects as s on s.subject_id = d.wine_id
    left join page_codes as c on c.reference_id = d.finding_id
),

portraits as ({{ portrait(ref('mart_review_words'), "subjects", var("portrait"), "pages") }})

select
    p.subject_id as wine_id,
    w.vintage,
    p.level,
    p.reviews,
    p.pages,
    p.pages_without_year,
    p.year_from,
    p.year_to,
    p.said,
    p.disagrees,
    p.apart_level,
    p.apart_reviews,
    p.apart_year_from,
    p.apart_year_to,
    p.sets_apart
from portraits as p
inner join {{ ref('int_wine_enriched') }} as w on w.wine_id = p.subject_id
