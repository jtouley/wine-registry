-- The average wine of each kind and how much wines of that kind differ, over the styles of the ontology.
select
    {{ wine_kind("colour", "is_sparkling") }} as wine_kind,
    [{% for axis in axes() %}avg({{ axis }}){{ ", " if not loop.last }}{% endfor %}]::float[7] as average,
    -- Whites hardly differ in tannin; without a floor, a little of it would outweigh everything else.
    [{% for axis in axes() %}
        greatest(stddev_pop({{ axis }}), {{ var("recommendations")["taste"]["profile"]["smallest_spread"] }}){{ ", " if not loop.last }}
    {% endfor %}]::float[7] as spread
from {{ staged('ontology_styles') }}
where {{ axes() | join(" is not null and ") }} is not null
group by all
