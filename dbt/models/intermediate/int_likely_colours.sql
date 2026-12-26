-- The colour a wine most likely is, by the outside wines (int_outside_colours): for int_wine_colours, which takes it only where
-- nothing tells the colour. First the same maker's wines of that name and place, when all of them have one colour, else all
-- wines of the place, when two thirds of them have one (likely_colour in config/recommendations.yaml). Never stated by anyone.
with counted as (
    select
        wine_id,
        place_colours,
        colour,
        sum(of_the_wine) over of_all as same_wines,
        max(of_the_wine) over of_all as same_wines_of_one_colour,
        of_the_wine > 0 and of_the_wine = same_wines as is_the_wines,
        case when is_the_wines then 'wine' else 'place' end as basis,
        case when is_the_wines then same_wines else sum(of_the_place) over of_all end as outside_wines,
        case when is_the_wines then of_the_wine else of_the_place end / outside_wines as share
    from {{ ref('int_outside_colours') }}
    window of_all as (partition by wine_id)
)

select
    wine_id,
    colour,
    basis,
    share,
    outside_wines
from counted
where
    {{ makes_colour("place_colours", "colour") }}
    -- Where the maker sells that very name in two colours, nothing is better than a guess.
    and same_wines = same_wines_of_one_colour
    and (
        is_the_wines
        or (
            share >= {{ var("recommendations")["likely_colour"]["share"] }}
            and outside_wines >= {{ var("recommendations")["likely_colour"]["min_wines"] }}
        )
    )
-- Of a share above a half there is one colour.
qualify row_number() over (partition by wine_id order by is_the_wines desc, share desc, colour asc) = 1
