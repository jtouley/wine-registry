-- Each wine on record, here, on order or gone, with the keys a portrait finds its reviews by (macros/portrait.sql).
with grape_words as (
    select
        grape_id,
        list_distinct(flatten(list({{ words_of("name_norm") }}))) as words
    from {{ ref('ontology_grape_names') }}
    group by grape_id
)

select
    w.wine_id as subject_id,
    {{ words_of("concat_ws(' ', w.cuvee, w.classification)") }} as name_words,
    {{ words_of("concat_ws(' ', w.appellation_label, w.appellation_name)") }} as place_words,
    {{ words_of("coalesce(w.producer, '')") }} as producer_words,
    {{ house("coalesce(w.producer, '')") }} as house_words,
    {{ maker_key("producer_words", "coalesce(w.producer, '')") }} as maker_key,
    {{ designation("name_words", "producer_words || coalesce(g.words, [])") }} as name,
    {{ designation("name_words || place_words", "producer_words || coalesce(g.words, [])") }} as core,
    {{ house_name("house_words") }} as house_name,
    {{ house_kind("house_words") }} as house_kind,
    coalesce(
        w.hierarchy, nullif({{ normalise("coalesce(w.appellation_label, w.region, w.country, '')") }}, '')
    ) as place_key,
    -- The appellation a vineyard or a cru lies in: the sources name no finer place, so maker and kind go by it.
    coalesce(p.base_hierarchy, place_key) as at_place,
    coalesce(n.level = 'country', w.appellation_label is null and w.region is null) as at_country,
    w.colour,
    w.grapes,
    k.grape_id as kind_grape,
    w.vintage
from {{ ref('int_wine_enriched') }} as w
left join {{ ref('ontology_appellations') }} as n on w.appellation_id = n.appellation_id
left join {{ ref('int_appellation_bases') }} as p on w.appellation_id = p.appellation_id
left join grape_words as g on w.grapes[1] = g.grape_id
-- What its kind goes by: its main grape, else the only one that is usual there. A blend is no kind of its own.
left join {{ ref('ontology_grapes') }} as k
    on
        k.grape_id = coalesce(w.grapes[1], case when len(w.usual_grapes) = 1 then w.usual_grapes[1] end)
        and not k.is_blend
