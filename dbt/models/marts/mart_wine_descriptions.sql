-- What pages say of the taste of a wine. A page about another year or another wine describes that one, and the extract of a
-- search result or an AI's answer is no page.
select
    f.finding_id,
    f.wine_id,
    coalesce(w.display_name, f.wine_name) as wine_name,
    f.page_vintage as vintage,
    f.taste_words,
    f.url,
    f.publisher,
    f.publisher_kind,
    f.read_on
from {{ ref('raw_web_facts') }} as f
left join {{ ref('int_wine_enriched') }} as w on w.wine_id = f.wine_id
where
    f.read_as = 'page'
    and f.about in ('this_wine', 'any_vintage')
    and f.taste_words is not null
    -- A wine whose bottle was entered by mistake is not on record any more.
    and coalesce(w.display_name, f.wine_name) is not null
