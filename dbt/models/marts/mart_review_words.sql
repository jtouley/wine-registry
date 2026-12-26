-- Each outside wine of a known producer with what its review says and the keys a portrait finds it by.
with names as (
    select unnest(reference_ids) as reference_id, producer_words, name_words from {{ ref('mart_wine_names') }}
),

places as (
    select n.name_norm, p.hierarchy
    from {{ staged('ontology_names') }} as n
    inner join {{ staged('ontology_appellations') }} as p using (appellation_id)
),

blends as (
    select grape_id from {{ staged('ontology_grapes') }} where is_blend
),

wines as (
    select
        w.reference_id,
        w.producer,
        {{ house("w.producer") }} as house_words,
        w.vintage,
        w.colour,
        case when w.grape_id not in (select grape_id from blends) then w.grape_id end as grape_id,
        w.note_text is not null as has_text,
        n.producer_words,
        n.name_words,
        coalesce(w.appellation_label, w.region, '') as place,
        {{ words_of("place") }} as place_words,
        {{ words_of("coalesce(w.variety, '')") }} as grape_words,
        nullif({{ normalise("place") }}, '') as place_name
    from {{ ref('dim_reference_wines') }} as w
    inner join names as n on n.reference_id = w.reference_id
),

keyed as (
    select
        *,
        coalesce(
            nullif(
                list_filter(producer_words, lambda x: not list_contains(
                    {{ var("recommendations")["matching"]["generic_words"] }}, x
                )), []
            ), producer_words
        ) as maker
    from wines
)

select
    k.reference_id,
    array_to_string(list_sort(k.maker), ' ') || {{ other_letters("k.producer") }} as maker_key,
    {{ designation("k.name_words || k.place_words", "k.maker || k.grape_words") }} as core,
    k.place_words,
    {{ house_name("k.house_words") }} as house_name,
    {{ house_kind("k.house_words") }} as house_kind,
    coalesce(p.hierarchy, k.place_name) as place_key,
    k.vintage,
    k.colour,
    k.grape_id,
    k.has_text,
    coalesce(c.codes, []) as codes
from keyed as k
left join places as p on p.name_norm = k.place_name
left join {{ ref('int_review_codes') }} as c on c.reference_id = k.reference_id
