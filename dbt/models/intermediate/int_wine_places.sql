-- The place and the colour of each wine as the owner and the label say them, to hold a web page against: what only reference
-- data says is left out, since it gives way to a page. The words of the wine tell its colour too, and so does a place that
-- makes one only.
with stated as (
    select
        wine_id,
        {{ spaced_words("concat_ws(' ', cuvee, classification)") }} as title,
    {% for fact in ["appellation_label", "region_label", "country_label", "colour"] %}
    case
        when not list_contains(only_in_reference_data, '{{ fact }}') then {{ fact }}
    end as {{ fact }}{{ "," if not loop.last }}
    {% endfor %}
    from {{ ref('int_wine_claims') }}
)

select
    s.wine_id,
    coalesce(s.appellation_label, concat_ws(', ', s.region_label, s.country_label)) as place,
    coalesce(
        s.colour, {{ colour_in_title("s.title", "''") }}, case when len(a.colours) = 1 then a.colours[1] end
    ) as colour,
    list_filter([a.hierarchy, r.hierarchy, k.hierarchy], lambda h: h is not null) as places
from stated as s
left join {{ ref('int_place_names') }} as a on a.name_norm = {{ normalise("s.appellation_label") }}
left join {{ ref('int_place_names') }} as r on r.name_norm = {{ normalise("s.region_label") }}
left join {{ ref('int_place_names') }} as k on k.name_norm = {{ normalise("s.country_label") }}
