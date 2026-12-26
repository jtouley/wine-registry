-- The colours of the outside wines that are like each wine: how many of its place have each colour (of_the_place), and how many of
-- them are the same maker's of that name (of_the_wine). A "same wine" needs a word of its own beyond the maker and the place:
-- else the maker's other wine of the place would answer.
with labels as (
    select
        appellation_label,
        {{ normalise("appellation_label") }} as name_norm
    from {{ ref('corpus') }}
    where appellation_label is not null
    group by appellation_label
),

makers as (
    select
        producer,
        list_sort({{ maker_words("producer") }}) as maker_words
    from {{ ref('corpus') }}
    where producer is not null
    group by producer
)

select
    w.wine_id,
    c.wine_colour as colour,
    {{ makes_colour("w.place_colours", "c.wine_colour") }} as is_of_the_place,
    count(*) as of_the_place,
    count(*) filter (
        where case
            when w.maker_words <> [] and w.name_words <> [] and w.maker_words = m.maker_words
                then list_has_all(string_split({{ normalise("r.title") }}, ' '), w.name_words)
            else false
        end
    ) as of_the_wine
from {{ ref('int_wines_by_name') }} as w
inner join {{ ref('int_appellation_bases') }} as b on w.base_id = b.base_id
inner join {{ ref('ontology_names') }} as n on b.appellation_id = n.appellation_id
inner join labels as l on n.name_norm = l.name_norm
inner join {{ ref('corpus') }} as r on l.appellation_label = r.appellation_label
inner join {{ ref('int_outside_wines') }} as c on r.reference_id = c.reference_id
left join makers as m on r.producer = m.producer
where c.wine_colour is not null
group by w.wine_id, w.place_colours, c.wine_colour
