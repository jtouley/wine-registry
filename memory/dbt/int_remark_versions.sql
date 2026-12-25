-- Every remark, also one that no longer counts: the words that it goes back to, the wines on record it is about, and which
-- remark counts instead of it (taste.remarks.standing in Python has the same rule). Two computers can have noted the same
-- words, or replaced the same remark: of all that goes back to the same first words one counts, the latest. Somebody else's
-- words never count instead of the owner's, whichever came later.
with recursive remarks as (
    -- Taken back is also what another computer had noted in the same words before that.
    select
        * replace (coalesce(noted_at, recorded_at) as noted_at),
        said_by is null or confirmed_on is not null as is_own,
        to_json([
            words, said_on::varchar, kind, about_kind, about::varchar, about_name, any_vintage::varchar, occasion, meant_for, said_by,
            corrects::varchar
        ])::varchar as content,
        coalesce(recorded_at <= max(recorded_at) filter (where taken_back) over (partition by content), false) as is_gone,
        coalesce(taken_back_on, {{ local("recorded_at") }}::date) as day_taken_back,
        case
            when taken_back then day_taken_back
            when is_gone then arg_max(day_taken_back, recorded_at) filter (where taken_back) over (partition by content)
        end as gone_on
    from {{ ref('raw_taste_remarks') }}
),

versions as (
    -- A remark and all that took its place, one after the other. Its reason was given `since` it was first noted: one that
    -- corrects nothing new only puts the words right.
    select
        remark_id,
        content as first_content,
        -- Noted on two computers, it was given when the first of them noted it.
        case when is_gone then noted_at else min(noted_at) over (partition by content, is_gone) end as since,
        coalesce(corrects, []) as corrects
    from remarks
    where replaces is null
    union all
    select
        r.remark_id,
        v.first_content,
        case when list_has_all(v.corrects, coalesce(r.corrects, [])) then v.since else r.noted_at end,
        coalesce(r.corrects, [])
    from remarks as r
    inner join versions as v on v.remark_id = r.replaces
),

said as (
    select
        r.* exclude (content, day_taken_back),
        v.first_content,
        v.since,
        -- What the owner said is replaced only by what they said.
        exists (
            select * from remarks as later
            where later.replaces = r.remark_id and not later.is_gone and (later.is_own or not r.is_own)
        ) as is_replaced
    from remarks as r
    inner join versions as v on v.remark_id = r.remark_id
),

counting as (
    select first_content, remark_id as counts_instead
    from said
    where not is_gone
    qualify row_number() over (
        partition by first_content order by is_own desc, is_replaced, recorded_at desc, remark_id desc
    ) = 1
),

names as (
    select
        wine_id,
        concat_ws(
            '|',
            {{ normalise("producer") }},
            {{ normalise("cuvee") }},
            coalesce(appellation_id, {{ normalise("appellation_label") }}),
            colour
        ) as wine
    from {{ ref('int_wine_enriched') }}
),

-- That a bottle was entered by mistake takes back nothing of what they said about its wine.
bottles as (
    select e.bottle_id, coalesce(any_value(b.wine_id), arg_max(e.wine_id, e.recorded_at)) as wine_id
    from {{ ref('raw_bottle_events') }} as e
    left join {{ ref('int_bottle_states') }} as b on b.bottle_id = e.bottle_id and b.is_current
    group by e.bottle_id
),

subjects as (
    select s.remark_id, s.about_kind, coalesce(s.any_vintage, false) as any_vintage, a.about
    from said as s, unnest(s.about) as a (about)
),

wines as (
    select s.remark_id, b.wine_id
    from subjects as s
    inner join bottles as b on b.bottle_id = s.about
    where s.about_kind = 'bottle'
    union
    select remark_id, about from subjects where about_kind = 'wine'
    union
    select s.remark_id, other.wine_id
    from subjects as s
    inner join names as own on own.wine_id = s.about
    inner join names as other on other.wine = own.wine
    where s.any_vintage
)

select
    s.*,
    coalesce(w.wine_ids, []) as wine_ids,
    case when not s.is_gone then c.counts_instead end as counts_instead
from said as s
left join (select remark_id, list(wine_id order by wine_id) as wine_ids from wines group by remark_id) as w
    on w.remark_id = s.remark_id
left join counting as c on c.first_content = s.first_content
