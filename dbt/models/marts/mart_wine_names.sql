-- The outside wines by name: the years and sources of one wine in one row, with the words it can be found by.
-- A title is "<producer> <year> <name> (<place>)"; producer, year and place are taken off, and the rest is the name.
with placed as (
    select
        *,
        coalesce(appellation_label, region) as place,
        -- What else stands in brackets at the end belongs to the name: "Estate Malbec (Reserve Selection)".
        case when ends_with(title, '(' || place || ')') then left(title, -length(place) - 2) else title end as unplaced
    from {{ ref('dim_reference_wines') }}
    where producer is not null
),

titles as (
    select
        * exclude (unplaced),
        trim(case
            when starts_with(lower(unplaced), lower(producer)) then substr(unplaced, length(producer) + 1)
            else unplaced
        end) as dated_name
    from placed
),

named as (
    select
        *,
        trim(regexp_replace(dated_name, '^NV\s+|\b' || coalesce(vintage::varchar, 'NV') || '\b', '')) as name
    from titles
),

worded as (
    select
        w.* exclude (name),
        nullif(w.name, '') as name,
        {{ words_of("producer") }} as producer_words,
        {{ words_of("w.name") }} as name_words,
        -- With what its place lies in, because a label may name the vineyard and a person "Burgundy".
        {{ words_of("concat_ws(' ', variety, appellation_label, w.region, w.country, p.hierarchy)") }} as other_words,
        place_key
    from (select *, {{ normalise("coalesce(place, '')") }} as place_key from named) as w
    left join {{ staged('ontology_names') }} as n on n.name_norm = w.place_key
    left join {{ staged('ontology_appellations') }} as p using (appellation_id)
),

keyed as (
    select
        *,
        -- What the rows of one wine share. A name made of nothing but such words keeps them. Letters that are not Latin make no
        -- words to be found by, but they tell two wines apart.
        array_to_string(list_sort(
            coalesce(nullif(list_filter(name_words, lambda w: not list_contains({{ var("same_wine_without") }}, w)), []), name_words)
        ), ' ') || {{ other_letters("coalesce(name, '')") }} as name_key,
        array_to_string(list_sort(producer_words), ' ') || {{ other_letters("producer") }} as producer_key
    from worded
)

select
    (row_number() over (order by producer_key, name_key, place_key, colour))::integer as wine_number,
    any_value(producer order by reference_id) as producer,
    any_value(name order by reference_id) as name,
    colour,
    any_value(place order by reference_id) as place,
    coalesce(list(distinct grape_id order by grape_id) filter (where grape_id is not null), []) as grape_ids,
    list_sort(list_distinct(flatten(list(coalesce(vintages, case when vintage is null then [] else [vintage] end))))) as vintages,
    list_sort(any_value(producer_words order by reference_id)) as producer_words,
    list_sort(list_distinct(flatten(list(name_words)))) as name_words,
    list_sort(list_distinct(flatten(list(other_words)))) as other_words,
    list(reference_id order by reference_id) as reference_ids
from keyed
group by producer_key, name_key, place_key, colour
