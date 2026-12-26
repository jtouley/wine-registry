-- The colour of every wine and whether it sparkles, with what tells it (colour_basis): what was stated, else what its label
-- says, else what its appellation implies. A colour on a page that was read comes after all that the label tells. After that
-- come the grapes, when they share a colour and the appellation makes such a wine: Champagne is made of black grapes too, and
-- so is the rosé of Provence. When nothing tells it and no grape is on record, the colour that the outside wines make likely
-- is taken (int_likely_colours), and said to be likely; mart_review_queue still asks for it. ontology.style() in Python reads
-- the appellation and the grapes alike.
with grape_colours as (
    select
        p.wine_id,
        min(g.colour) as colour
    from {{ ref('int_wine_labels') }} as p
    cross join unnest(p.stated_grapes) as s (grape_id)
    inner join {{ ref('ontology_grapes') }} as g on s.grape_id = g.grape_id
    group by p.wine_id
    having count(distinct g.colour) = 1
),

-- An appellation whose every style is that of a sparkling wine makes no other.
sparkling_places as (
    select scope_id as appellation_id
    from {{ ref('ontology_styles') }}
    where scope = 'appellation'
    group by scope_id
    having bool_and(is_sparkling)
)

select
    p.wine_id,
    coalesce(t.cuvee_colours, []) as colours_in_cuvee,
    coalesce(
        p.stated_sparkling, case when t.is_sparkling or s.appellation_id is not null then true end
    ) as told_sparkling,
    coalesce(told_sparkling, false) as is_sparkling,
    coalesce(
        {{ colour_in_title("p.title", "''") }},
        case when len(t.label_colours) = 1 then t.label_colours[1] end,
        -- Without its accent, rosé can be a flower.
        case when len(t.cuvee_colours) = 1 then nullif(t.cuvee_colours[1], 'rose') end
    ) as label_colour,
    -- Not of grapes of the other colour: then the place or the grapes are not right, and neither tells.
    case
        when
            len(p.place_colours) = 1
            and (g.colour is null or g.colour = p.place_colours[1] or p.place_colours[1] = 'rose')
            then p.place_colours[1]
    end as only_colour,
    -- Not against the grapes that somebody stated. Red ones make a rosé too, and a white wine that sparkles; white ones an
    -- orange wine.
    case
        when
            p.has_grapes_of_a_page
            or g.colour is null
            or p.colour_on_a_page = g.colour
            or (g.colour = 'red' and p.colour_on_a_page = 'rose')
            or (g.colour = 'red' and p.colour_on_a_page = 'white' and told_sparkling)
            or (g.colour = 'white' and p.colour_on_a_page = 'orange')
            then p.colour_on_a_page
    end as page_colour,
    -- Not against a word in the cuvée that may mean another colour.
    case
        when
            colours_in_cuvee = []
            and {{ makes_colour("p.place_colours", "g.colour") }}
            and not (g.colour = 'red' and r.appellation_id is not null)
            then g.colour
    end as grape_colour,
    -- Not of a wine with grapes on record, a colour word in its cuvée, or bubbles: then more is known than a share can weigh.
    case
        when
            p.stated_grapes = []
            and p.unknown_grapes = []
            and colours_in_cuvee = []
            and not coalesce(told_sparkling, false)
            then k.colour
    end as likely_colour,
    coalesce(p.stated_colour, label_colour, only_colour, page_colour, grape_colour, likely_colour) as colour,
    case
        when p.stated_colour is not null then 'stated'
        when label_colour is not null then 'label'
        when only_colour is not null then 'appellation'
        when page_colour is not null then 'page'
        when grape_colour is not null then 'grape'
        when likely_colour is not null then 'likely_' || k.basis
        else 'unknown'
    end as colour_basis
from {{ ref('int_wine_labels') }} as p
left join {{ ref('int_wine_label_words') }} as t on p.wine_id = t.wine_id
left join grape_colours as g on p.wine_id = g.wine_id
left join sparkling_places as s on p.appellation_id = s.appellation_id
left join {{ ref('ontology_rose_places') }} as r on p.appellation_id = r.appellation_id
left join {{ ref('int_likely_colours') }} as k on p.wine_id = k.wine_id
