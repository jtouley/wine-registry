-- The outside wines by name: the years and sources of one wine in one row, with the words it can be found by. A title is
-- "<producer> <year> <name> (<place>)"; producer, year and place are taken off, and the rest is the name. How they are written is
-- as the first of the rows has it.
with titles as (
    select
        c.reference_id,
        c.producer,
        c.vintage,
        c.vintages,
        w.wine_colour,
        w.grape_id,
        coalesce(c.appellation_label, c.region) as place,
        -- What else stands in brackets at the end belongs to the name: "Estate Malbec (Reserve Selection)".
        case
            when ends_with(c.title, '(' || place || ')') then left(c.title, -length(place) - 2)
            else c.title
        end as unplaced,
        trim(
            case
                when starts_with(lower(unplaced), lower(c.producer)) then substr(unplaced, length(c.producer) + 1)
                else unplaced
            end
        ) as dated_name,
        nullif(trim(regexp_replace(
            dated_name, '^NV\s+|\b' || coalesce(cast(c.vintage as varchar), 'NV') || '\b', ''
        )), '') as wine_name,
        {{ words_of("c.producer") }} as made_by,
        {{ words_of("coalesce(wine_name, '')") }} as called,
        {{ normalise("coalesce(place, '')") }} as place_key,
        -- With what its place lies in, because a label may name the vineyard and a person "Burgundy".
        {{ words_of("concat_ws(' ', c.variety, c.appellation_label, c.region, c.country, p.hierarchy)") }}
            as described,
        -- What the rows of one wine share. A name made of nothing but such words keeps them. Letters that are not Latin make
        -- no words to be found by, but they tell two wines apart.
        array_to_string(list_sort(coalesce(
            nullif(list_filter(
                called, lambda x: not list_contains({{ var("same_wine_without") }}, x)
            ), []), called
        )), ' ') || {{ other_letters("coalesce(wine_name, '')") }} as name_key,
        array_to_string(list_sort(made_by), ' ') || {{ other_letters("c.producer") }} as producer_key
    from {{ ref('corpus') }} as c
    inner join {{ ref('int_outside_wines') }} as w on c.reference_id = w.reference_id
    left join {{ ref('ontology_names') }} as n
        on n.name_norm = {{ normalise("coalesce(c.appellation_label, c.region, '')") }}
    left join {{ ref('ontology_appellations') }} as p on n.appellation_id = p.appellation_id
    where c.producer is not null
)

select
    cast(row_number() over (
        order by producer_key asc, name_key asc, place_key asc, wine_colour asc
    ) as integer) as wine_number,
    arg_min(producer, (reference_id, producer)) as producer,
    arg_min(wine_name, (reference_id, wine_name)) as name,
    wine_colour as colour,
    arg_min(place, (reference_id, place)) as place,
    coalesce(list(distinct grape_id order by grape_id) filter (where grape_id is not null), []) as grape_ids,
    list_sort(list_distinct(flatten(list(
        coalesce(vintages, case when vintage is null then [] else [vintage] end)
    )))) as vintages,
    list_sort(arg_min(made_by, (reference_id, made_by))) as producer_words,
    list_sort(list_distinct(flatten(list(called)))) as name_words,
    list_sort(list_distinct(flatten(list(described)))) as other_words,
    list_sort(list_distinct(producer_words || name_words || other_words)) as all_words,
    array_to_string(producer_words, ' ') as maker,
    list(reference_id order by reference_id) as reference_ids
from titles
group by producer_key, name_key, place_key, wine_colour
