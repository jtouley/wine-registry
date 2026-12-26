-- The grape of each outside wine, by the name of its variety, and its colour. The source's comes first, then the one the title plainly
-- states, the one the review does, and the grape's. A rosé of Pinot Noir is no red.
with titles as (
    select
        reference_id,
        colour,
        variety,
        -- Without the maker's name in front, which may be Rosato.
        {{ spaced_words(
            "case when starts_with(lower(title), lower(producer)) then substr(title, length(producer) + 1)"
            " else title end"
        ) }} as words
    from {{ ref('corpus') }}
)

select
    t.reference_id,
    v.grape_id,
    coalesce(
        t.colour, {{ colour_in_title("t.words", "coalesce(v.spaced, '')") }}, r.colour, v.grape_colour
    ) as wine_colour,
    -- A rosé of a white grape or blend, such as a Champagne, has no style of its own: it keeps the white's.
    case when wine_colour = 'rose' and v.grape_colour = 'white' then 'white' else wine_colour end as style_colour
from titles as t
left join {{ ref('int_variety_grapes') }} as v on t.variety = v.variety
left join {{ ref('int_review_colours') }} as r on t.reference_id = r.reference_id
