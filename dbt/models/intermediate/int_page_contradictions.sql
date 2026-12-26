-- Where pages say something else of a wine in the cellar than the owner or the label. A page may name more grapes than these, but not
-- leave out one of them, and a place inside theirs, or around it, is no other place.
with facts as (
    select
        w.wine_id,
        f.page,
        case f.fact
            when 'colour'
                then
                    case
                        when w.colour_basis in ('stated', 'label', 'appellation') and f.said <> w.colour
                            then 'the colour ' || f.said || ', on record ' || w.colour
                        -- Then the grapes on record are those of another colour, or it would count (int_wine_traits).
                        when
                            w.lacks_a_colour
                            and not f.is_disputed
                            then 'the colour ' || f.said || ', on record ' || array_to_string(w.grapes, ', ')
                    end
            when 'abv'
                then
                    case
                        when abs(f.abv - w.abv) > {{ var("web_facts")["abv_may_differ"] }}
                            then f.said || ' % alcohol, on record ' || w.abv || ' %'
                    end
            when 'grapes'
                then
                    case
                        when
                            f.knows_all_grapes
                            and w.grapes <> []
                            and not list_has_all(map_keys(f.shares), w.grapes)
                            then 'the grapes ' || f.said || ', on record ' || array_to_string(w.grapes, ', ')
                    end
        end as otherwise
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('int_page_facts') }} as f on w.wine_id = f.wine_id
    where w.is_here
    union all by name
    select
        w.wine_id,
        f.contradicting_page as page,
        f.contradicted_by_page as otherwise
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('int_wine_facts') }} as f on w.wine_id = f.wine_id
    where w.is_here
    union all by name
    select
        w.wine_id,
        {{ clean("p.publisher") }} || ', ' || p.url as page,
        array_to_string(f.otherwise, ' and ') || ', so nothing of it is used' as otherwise
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('int_page_fit') }} as f on w.wine_id = f.wine_id
    inner join {{ ref('int_page_makers') }} as p on f.finding_id = p.finding_id
    where w.is_here and f.otherwise <> []
    -- A page that was read twice contradicts once.
    group by w.wine_id, f.finding_id, page, f.otherwise
)

select
    wine_id,
    page,
    otherwise
from facts
where otherwise is not null
