-- A remark and all that took its place, one after the other, each with the words that came first (first_content). Its reason was
-- given `since` it was first noted: one that corrects nothing new only puts the words right. By hand, because a remark can have
-- been replaced any number of times.
with recursive versions as (
    select
        remark_id,
        content as first_content,
        -- Noted on two computers, it was given when the first of them noted it.
        case when is_gone then given_at else min(given_at) over (partition by content, is_gone) end as since,
        coalesce(corrects, []) as corrects,
        cast([] as struct(said_on date, words varchar)[]) as said_before
    from {{ ref('int_taste_lines') }}
    where replaces is null
    union all
    select
        r.remark_id,
        v.first_content,
        case when list_has_all(v.corrects, coalesce(r.corrects, [])) then v.since else r.given_at end as since,
        coalesce(r.corrects, []) as corrects,
        -- What they had said before in other words, the latest first. It no longer counts, and it was said.
        case
            when p.is_own and not p.is_gone and p.words <> r.words
                then list_prepend({ 'said_on': p.said_on, 'words': p.words }, v.said_before)
            else v.said_before
        end as said_before
    from {{ ref('int_taste_lines') }} as r
    inner join versions as v on r.replaces = v.remark_id
    inner join {{ ref('int_taste_lines') }} as p on r.replaces = p.remark_id
)

select
    remark_id,
    first_content,
    since,
    said_before
from versions
