-- Outside wines with a structure: the style of the grape in the wine's colour, moved by the words of the review. An
-- axis the source gives stands as given. A grape the ontology does not know leaves the axes null.
with structured as (
    select
        {% for column in [
            "reference_id", "corpus", "title", "producer", "vintage", "vintages", "variety", "grapes", "country", "region",
            "appellation_label", "price_usd", "rating", "abv", "note_text", "text_sha",
        ] %}
        c.{{ column }},
        {% endfor %}
        w.grape_id,
        w.wine_colour as colour,
        {% for axis in ["acidity", "body", "tannin"] %}
        coalesce(c.{{ axis }}, {{ shifted("s." ~ axis, "m." ~ axis) }}) as {{ axis }},
        {% endfor %}
        {% for axis in ["minerality", "oak_level", "fruit_ripeness", "aromatic_spice"] %}
        {{ shifted("s." ~ axis, "m." ~ axis) }} as {{ axis }},
        {% endfor %}
        case
            when coalesce(c.acidity, c.body, c.tannin) is not null then 'source'
            when s.scope_id is not null then 'grape'
            else 'unknown'
        end as structure_basis
    from {{ ref('corpus') }} as c
    inner join {{ ref('int_outside_wines') }} as w on c.reference_id = w.reference_id
    left join {{ ref('ontology_styles') }} as s
        on s.scope = 'grape' and w.grape_id = s.scope_id and w.style_colour = s.colour
    left join {{ ref('int_reference_words') }} as m on c.reference_id = m.reference_id
)

select
    *,
    {{ structure_vector() }} as structure_vector
from structured
