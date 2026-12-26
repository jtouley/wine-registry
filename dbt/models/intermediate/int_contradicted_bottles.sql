-- Events that contradict others of the same bottle, one row per bottle.
select
    e.bottle_id,
    -- Of a bottle whose log holds no event that can have happened, the wine that was named first.
    coalesce(min(b.wine_id), arg_min(e.wine_id, (e.place, e.wine_id))) as wine_id,
    bool_or(e.contradiction = 'never_acquired') as was_never_acquired,
    min(e.settled_type) filter (
        where e.contradiction = 'settled_otherwise' and e.event_type <> e.settled_type
    ) as disputed,
    bool_or(e.contradiction = 'before_it_arrived') as has_not_arrived,
    bool_and(e.is_possible) as counts,
    string_agg(
        replace(e.event_type, '_', ' ') || ' on ' || coalesce({{ minute('e.occurred_at') }}, 'a day nobody named')
        || case e.contradiction
            when 'after_the_end'
                then ', after it was ' || replace(e.end_type, '_', ' ') || ' on '
                    || coalesce({{ minute('e.end_at') }}, 'a day nobody named')
            when 'acquired_again' then ', though it was acquired before'
            when 'ordered_again' then ', though it was ordered before'
            when 'never_ordered' then ', though it was never on order'
            when 'before_it_arrived' then ', though it has not arrived'
            when 'settled_otherwise'
                then ', though it ' || {{ order_came_to('e.settled_type') }} || ' on '
                    || coalesce({{ minute('e.settled_at') }}, 'a day nobody named')
            when 'before_it_was_ordered' then ', before it was ordered on ' || {{ minute('e.ordered_at') }}
            when 'before_it_was_acquired' then ', before it was acquired on ' || {{ minute('e.acquired_at') }}
            else ''
        end
        || ' (event_id ' || e.event_id || ')',
        '; ' order by e.place, e.event_id
    ) as said
from {{ ref('int_bottle_events') }} as e
left join {{ ref('int_bottles') }} as b on e.bottle_id = b.bottle_id
where e.contradiction is not null
group by e.bottle_id
