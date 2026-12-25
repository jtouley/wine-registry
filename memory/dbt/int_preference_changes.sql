-- The statements on what they like and buy in general, each with the days it held. On every day on which something was
-- said, confirmed or taken back, those hold that hold by the rules of fct_buying_habits and int_remark_versions: not taken back
-- by then, and not replaced by one that counts. So one that was replaced holds again once its successor is taken back.
-- What waits for a yes is not here. One that ends no other and is ended by none is a preference of its own.
with recursive said as (
    select
        statement_id,
        'buying' as kind,
        any_value(words) as words,
        any_value(said_on) as said_on,
        any_value(said_by) as said_by,
        any_value(confirmed_on) as confirmed_on,
        any_value(until) + 1 as holds_until,
        any_value(taken_back_on) as taken_back_on,
        any_value(replaces) as replaces,
        bool_or(taken_back) as taken_back,
        max(recorded_at) as recorded_at,
        min(noted_at) as noted_at
    from {{ ref('raw_buying_habits') }}
    group by statement_id
    having bool_and(to_confirm is null)
    union all by name
    select
        remark_id as statement_id,
        'opinion' as kind,
        words,
        said_on,
        said_by,
        confirmed_on,
        null as holds_until,
        gone_on as taken_back_on,
        case when replaces is not null then [replaces] end as replaces,
        is_gone as taken_back,
        recorded_at,
        noted_at,
        first_content,
        first_value(remark_id) over (partition by first_content order by replaces is not null, noted_at, remark_id) as goes_back_to
    from {{ ref('int_remark_versions') }}
    where kind = 'opinion' and meant_for = 'themselves' and about_kind is null and about_name is null and is_own
),

dated as (
    select
        coalesce(confirmed_on, said_on, {{ local('noted_at') }}::date) as began_on,
        case when coalesce(confirmed_on, said_on) is null then 'recorded' else 'stated' end as valid_from_basis,
        * replace (
            case when taken_back then greatest(began_on, coalesce(taken_back_on, {{ local('recorded_at') }}::date)) end as taken_back_on
        )
    from said
),

days as (
    select began_on as day from dated
    union
    select taken_back_on from dated where taken_back_on is not null
),

alive as (
    select d.day, s.*
    from days as d
    inner join dated as s on s.began_on <= d.day and (s.taken_back_on is null or s.taken_back_on > d.day)
),

links as (
    select l.day, l.later, l.earlier
    from (select day, statement_id as later, unnest(replaces) as earlier from alive) as l
    inner join alive as s on s.day = l.day and s.statement_id = l.earlier
),

linked (day, statement_id, other) as (
    select day, statement_id, statement_id as other from alive
    union
    select k.day, k.statement_id, case when l.later = k.other then l.earlier else l.later end as other
    from linked as k
    inner join links as l on l.day = k.day and k.other in (l.later, l.earlier)
),

families as (
    select l.day, l.statement_id, coalesce(any_value(a.first_content), min(l.other)) as family
    from linked as l
    inner join alive as a on a.day = l.day and a.statement_id = l.statement_id
    group by l.day, l.statement_id
),

-- The statement that stands for its family on each day.
holding as (
    select a.day, a.statement_id, f.family
    from alive as a
    inner join families as f on f.day = a.day and f.statement_id = a.statement_id
    where not exists (select * from links as l where l.day = a.day and l.earlier = a.statement_id)
    qualify row_number() over (partition by a.day, f.family order by a.recorded_at desc, a.statement_id desc) = 1
),

-- What a statement took the place of, back to the first: the one it names first, and so on.
chains (statement_id, first_id) as (
    select statement_id, statement_id as first_id from dated
    union
    select c.statement_id, d.replaces[1] as first_id
    from chains as c
    inner join dated as d on d.statement_id = c.first_id
    where d.replaces[1] in (select statement_id from dated)
),

firsts as (
    select c.statement_id, coalesce(o.goes_back_to, c.first_id) as first_id
    from chains as c
    inner join dated as d on d.statement_id = c.first_id
    inner join dated as o on o.statement_id = c.statement_id
    where d.replaces[1] is null or d.replaces[1] not in (select statement_id from dated)
),

-- Two that go back to one but hold side by side, since the one between them was taken back, are two preferences.
side_by_side as (
    select distinct f.first_id
    from holding as h
    inner join firsts as f on f.statement_id = h.statement_id
    group by h.day, f.first_id
    having count(*) > 1
),

-- The days on which it stood without a break.
spells as (
    select statement_id, min(nth) as first_nth, max(nth) as last_nth
    from (
        select h.statement_id, d.nth, d.nth - row_number() over (partition by h.statement_id order by d.nth) as spell
        from holding as h
        inner join (select day, row_number() over (order by day) as nth from days) as d on d.day = h.day
    )
    group by statement_id, spell
),

ended as (
    select
        s.*,
        p.first_nth,
        b.day as valid_from,
        e.day as ended_on,
        n.statement_id as next_id
    from spells as p
    inner join dated as s on s.statement_id = p.statement_id
    inner join (select day, row_number() over (order by day) as nth from days) as b on b.nth = p.first_nth
    left join (select day, row_number() over (order by day) as nth from days) as e on e.nth = p.last_nth + 1
    left join families as f on f.day = e.day and f.statement_id = p.statement_id
    left join holding as n on n.day = e.day and n.family = f.family
)

select
    e.statement_id,
    case when x.first_id is null then f.first_id else e.statement_id end as preference_id,
    row_number() over (partition by preference_id order by e.valid_from)::integer as place,
    e.valid_from,
    least(e.holds_until, e.ended_on) as holds_until,
    e.kind,
    case when not e.taken_back then e.words end as words,
    e.said_on,
    e.said_by,
    e.confirmed_on,
    case when e.valid_from = e.began_on then e.valid_from_basis else 'stated' end as valid_from_basis,
    case
        when e.holds_until <= coalesce(e.ended_on, e.holds_until) then 'its_time_was_up'
        when e.taken_back_on = e.ended_on then 'taken_back'
        when e.ended_on is not null then 'replaced'
    end as ended_because,
    case when ended_because = 'replaced' then e.next_id end as replaced_by,
    e.recorded_at
from ended as e
inner join firsts as f on f.statement_id = e.statement_id
left join side_by_side as x on x.first_id = f.first_id
where e.holds_until is null or e.holds_until > e.valid_from
