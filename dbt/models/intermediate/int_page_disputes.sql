-- Where pages contradict each other about what nobody else states of a wine in the cellar.
select
    w.wine_id,
    f.fact,
    string_agg(f.said || ' (' || f.page || ')', ' or ' order by f.page asc, f.said asc) as said
from {{ ref('int_asked_wines') }} as w
inner join {{ ref('int_page_facts') }} as f on w.wine_id = f.wine_id
where
    w.is_here
    and f.is_disputed
    and case f.fact
        when 'producer' then w.producer is null
        when 'appellation_label' then w.appellation_label is null
        when 'colour' then w.lacks_a_colour
        when 'abv' then w.abv is null
        when 'grapes' then w.grapes = [] and w.unknown_grapes = []
        when 'grape_shares' then w.grapes <> [] and w.grape_shares is null
    end
group by w.wine_id, f.fact
