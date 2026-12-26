-- What Vivino says about each wine of the cellar: its own vintage first, then the wine across vintages, field by
-- field. A drinking window is only taken from the same vintage.
with matched as (
    select
        w.wine_id,
        v.vintage is not distinct from w.vintage as is_this_vintage,
        {% for field in ["acidity", "body", "tannin", "price_usd", "rating"] %}
        v.{{ field }},
        {% endfor %}
        case when is_this_vintage and v.window_start <= v.window_end then v.window_start end as window_start,
        case when is_this_vintage and v.window_start <= v.window_end then v.window_end end as window_end,
        row_number() over (
            partition by w.wine_id
            order by v.vintage is not distinct from w.vintage desc, v.fetched_at desc, v.vivino_key asc
        ) as closeness
    from {{ ref('int_wine_claims') }} as w
    inner join {{ ref('vivino_wines') }} as v on w.wine_id = v.wine_id
    where v.vintage is null or v.vintage = w.vintage
)

select
    wine_id,
    {% for field in ["acidity", "body", "tannin", "price_usd", "rating", "window_start", "window_end"] %}
    arg_min({{ field }}, (closeness, {{ field }})) as {{ field }},
    {% endfor %}
    count(coalesce(acidity, body, tannin)) > 0 as tells_the_taste
from matched
group by wine_id
