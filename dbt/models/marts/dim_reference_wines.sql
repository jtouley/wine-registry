-- Outside wines with a structure: the style of the grape in the wine's colour, moved by the words of the review. An
-- axis the source gives stands as given. A grape the ontology does not know leaves the axes null.
-- The colour is the source's, else the one the title plainly states, else the one the review does, else the grape's: a rosé
-- of Pinot Noir is no red.
with varieties as (
    select v.variety, g.grape_id, coalesce(o.colour, o.colour_in_reviews) as colour
    from (select distinct variety from {{ ref('stg_reference_corpus') }} where variety is not null) as v
    inner join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("v.variety") }}
    inner join {{ staged('ontology_grapes') }} as o on o.grape_id = g.grape_id
),

titles as (
    select
        *,
        -- Without the maker's name in front, which may be Rosato.
        {{ spaced_words("case when starts_with(lower(title), lower(producer)) then substr(title, length(producer) + 1)"
            ~ " else title end") }} as title_words,
        {{ spaced_words("variety") }} as variety_words
    from {{ ref('stg_reference_corpus') }}
),

wines as (
    select
        c.* exclude (colour, title_words, variety_words),
        v.grape_id,
        v.colour as grape_colour,
        coalesce(
            c.colour, {{ colour_in_title("c.title_words", "c.variety_words") }}, r.colour, v.colour
        ) as colour
    from titles as c
    left join varieties as v on v.variety = c.variety
    left join {{ ref('int_review_colours') }} as r on r.reference_id = c.reference_id
),

structured as (
    select
        w.* exclude (grape_colour) replace (
            {% for axis in ["acidity", "body", "tannin"] %}
            coalesce(w.{{ axis }}, {{ shifted("s." ~ axis, "m." ~ axis) }}) as {{ axis }}{{ "," if not loop.last }}
            {% endfor %}
        ),
        {% for axis in ["minerality", "oak_level", "fruit_ripeness", "aromatic_spice"] %}
        {{ shifted("s." ~ axis, "m." ~ axis) }} as {{ axis }},
        {% endfor %}
        case
            when coalesce(w.acidity, w.body, w.tannin) is not null then 'source'
            when s.scope_id is not null then 'grape'
            else 'unknown'
        end as structure_basis
    from wines as w
    left join {{ staged('ontology_styles') }} as s
        on s.scope = 'grape' and s.scope_id = w.grape_id
        -- A rosé of a white grape or blend, such as a Champagne, has no style of its own: it keeps the white's.
        and s.colour = case when w.colour = 'rose' and w.grape_colour = 'white' then 'white' else w.colour end
    left join {{ ref('int_reference_words') }} as m on m.reference_id = w.reference_id
)

select *, {{ structure_vector() }} as structure_vector
from structured
