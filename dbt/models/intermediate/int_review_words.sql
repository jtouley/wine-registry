-- Each outside wine of a known producer with what its review says and the keys a portrait finds it by.
with wines as (
    select
        c.reference_id,
        c.producer,
        c.vintage,
        w.wine_colour as colour,
        w.grape_id,
        c.note_text is not null as has_text,
        n.producer_words,
        n.name_words,
        coalesce(c.appellation_label, c.region, '') as place,
        nullif({{ normalise("place") }}, '') as place_name,
        {{ words_of("place") }} as place_words,
        coalesce(v.words, []) as grape_words,
        {{ house("c.producer") }} as house_words
    from {{ ref('int_outside_names') }} as n
    cross join unnest(n.reference_ids) as r (reference_id)
    inner join {{ ref('corpus') }} as c on r.reference_id = c.reference_id
    inner join {{ ref('int_outside_wines') }} as w on c.reference_id = w.reference_id
    left join {{ ref('int_variety_grapes') }} as v on c.variety = v.variety
)

select
    w.reference_id,
    {{ maker_key("w.producer_words", "w.producer") }} as maker_key,
    {{ designation("w.name_words || w.place_words", own_words("w.producer_words") ~ " || w.grape_words") }} as core,
    w.place_words,
    {{ house_name("w.house_words") }} as house_name,
    {{ house_kind("w.house_words") }} as house_kind,
    coalesce(p.hierarchy, w.place_name) as place_key,
    w.vintage,
    w.colour,
    -- A blend is no kind of its own.
    g.grape_id,
    w.has_text,
    coalesce(c.codes, []) as codes
from wines as w
left join {{ ref('ontology_names') }} as n on w.place_name = n.name_norm
left join {{ ref('ontology_appellations') }} as p on n.appellation_id = p.appellation_id
left join {{ ref('ontology_grapes') }} as g on w.grape_id = g.grape_id and not g.is_blend
left join {{ ref('int_review_codes') }} as c on w.reference_id = c.reference_id
