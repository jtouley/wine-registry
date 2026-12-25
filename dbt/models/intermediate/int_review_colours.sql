-- The colour a review states of its own wine, by the words of `reviews` in ontology/colour_words.yaml. Most reviews that
-- name another colour than the grape's speak of another wine, of a comparison or of a shade. So the text is written out
-- first: a comma where a clause ends, ^ where this wine is meant, | at a word that leads away from it. A colour counts
-- when it follows ^ within six words and without a | between. Words are two spaces apart, so that each has its own.
{%- set rules = var("review_colours") %}
{%- set colours = rules.states.values() | sum(start=[]) %}

with reviews as (
    select
        reference_id,
        nfc_normalize(lower(note_text)) as review,
        concat(' white', {{ spaced_words("variety") }}) as white_grape
    from {{ ref('stg_reference_corpus') }}
    where note_text is not null and variety is not null
),

clauses as (
    select
        reference_id,
        regexp_replace(review, '[.,;:!?()–—]+|\s-+\s', ' , ', 'g') as cut,
        concat('  ,  ', regexp_replace(cut, '[^\p{L}\p{N},]+', '  ', 'g'), '  ,  ') as spaced,
        -- "a white Grenache" is a white wine.
        replace(spaced, replace(white_grape, ' ', '  '), '  white  wine  ') as clause
    from reviews
    where
        regexp_matches(review, '{{ colours | join("|") }}') or contains(review, trim(white_grape))
),

marked as (
    select
        reference_id,
        clause,
        regexp_replace(clause, ' {{ any_of(rules.this_wine) }} ', ' ^ ', 'g') as opened,
        regexp_replace(opened, ' {{ any_of(rules.leads_away) }} ', ' | ', 'g') as closed,
        regexp_replace(closed, ' {{ any_of(colours) }}  {{ any_of(rules.not_before) }} ', ' | ', 'g') as said
    from clauses
),

stated as (
    select
        reference_id,
        case
            {%- for colour, phrases in rules.states.items() %}
            when
                regexp_matches(said, ' \^  (?:[\p{L}\p{N},]+  ){0,6}?{{ any_of(phrases) }} ')
                {%- if colour in rules.outright %}
                or regexp_matches(clause, ' {{ any_of(rules.outright[colour]) }} ')
                {%- endif %}
                then '{{ colour }}'
            {%- endfor %}
        end as colour
    from marked
)

select reference_id, colour
from stated
where colour is not null
