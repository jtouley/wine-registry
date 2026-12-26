-- What Vivino says about each wine of the cellar: its own vintage first, then the wine across vintages, field by
-- field. A drinking window is only taken from the same vintage.
with matched as (
    select
        w.wine_id,
        v.* exclude (wine_id, vintage),
        v.vintage is not distinct from w.vintage as same_vintage,
        row_number() over (partition by w.wine_id order by same_vintage desc, v.fetched_at desc, v.vivino_key) as closeness
    from {{ ref('int_wine_claims') }} as w
    inner join {{ ref('vivino_wines') }} as v on v.wine_id = w.wine_id
    where v.vintage is null or v.vintage = w.vintage
)

select
    wine_id,
    {% for field in ["acidity", "body", "tannin", "price_usd", "rating"] %}
    arg_min({{ field }}, closeness) as {{ field }},
    {% endfor %}
    {% for field in ["window_start", "window_end"] %}
    arg_min({{ field }}, closeness) filter (where same_vintage and window_start <= window_end) as {{ field }}{{ "," if not loop.last }}
    {% endfor %}
from matched
group by wine_id
