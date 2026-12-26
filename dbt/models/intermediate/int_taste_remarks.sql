-- The remarks that stand, with the wines on record they are about (taste.remarks.standing in Python has the same rule): not
-- taken back, and not replaced by one that wasn't. Two computers can have noted the same words, or replaced the same remark: of
-- all that goes back to the same first words one counts, the latest. Somebody else's words never count instead of the owner's,
-- whichever came later.
with recursive remarks as (
    -- Taken back is also what another computer had noted in the same words before that.
    select
        * replace (coalesce(noted_at, recorded_at) as noted_at),
        cast(to_json([
            words, cast(said_on as varchar), kind, about_kind, cast(about as varchar), about_name, cast(any_vintage as varchar), occasion, meant_for, said_by,
            cast(corrects as varchar)
        ]) as varchar) as content,
        coalesce(recorded_at <= max(recorded_at) filter (where taken_back) over (partition by content), false) as is_gone,
        said_by is null or confirmed_on is not null as is_own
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
        coalesce(corrects, []) as corrects,
        cast([] as struct(said_on date, words varchar)[]) as said_before
    from remarks
    where replaces is null
    union all
    select
        r.remark_id,
        v.first_content,
        case when list_has_all(v.corrects, coalesce(r.corrects, [])) then v.since else r.noted_at end,
        coalesce(r.corrects, []),
        -- What they had said before in other words, the latest first. It no longer counts, and it was said.
        case
            when before.is_own and not before.is_gone and before.words <> r.words
                then list_prepend({ 'said_on': before.said_on, 'words': before.words }, v.said_before)
            else v.said_before
        end
    from remarks as r
    inner join versions as v on v.remark_id = r.replaces
    inner join remarks as before on before.remark_id = r.replaces
),

said as (
    select
        r.* exclude (content, is_gone),
        list_filter(v.said_before, lambda one: one.words <> r.words) as said_before,
        v.first_content,
        v.since
    from remarks as r
    inner join versions as v on v.remark_id = r.remark_id
    where not r.is_gone
    qualify is_own or not bool_or(is_own) over (partition by v.first_content)
),

standing as (
    select *
    from said
    where remark_id not in (select replaces from said where replaces is not null)
    qualify row_number() over (
            partition by first_content order by is_own desc, recorded_at desc, remark_id desc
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
    left join {{ ref('int_bottles') }} as b on b.bottle_id = e.bottle_id
    group by e.bottle_id
),

subjects as (
    select s.remark_id, s.about_kind, coalesce(s.any_vintage, false) as any_vintage, a.about
    from standing as s, unnest(s.about) as a (about)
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
),

placed as (
    select
        s.*,
        coalesce(w.wine_ids, []) as wine_ids,
        case when s.about_kind = 'winery' then s.about else coalesce(w.wine_ids, []) end as subjects
    from standing as s
    left join (select remark_id, list(wine_id order by wine_id) as wine_ids from wines group by remark_id) as w
        on w.remark_id = s.remark_id
),

-- Which remark gives the reason that counts now for the wine of an earlier one. It follows the earlier one to what took its
-- place, unless that is about another wine, or came after it with a reason of its own.
corrected as (
    select old.remark_id, arg_max(new.remark_id, new.since) as corrected_by
    from placed as new, unnest(new.corrects) as c (remark_id)
    inner join versions as v on v.remark_id = c.remark_id
    inner join placed as old on v.first_content = old.first_content
    where
        new.since > old.since
        and case
            when len(new.subjects) > 0 and len(old.subjects) > 0 then list_has_any(new.subjects, old.subjects)
            else (len(new.subjects) > 0 or new.about_name is not null) and (len(old.subjects) > 0 or old.about_name is not null)
        end
    group by old.remark_id
)

select
    p.* exclude (first_content, since, subjects),
    c.corrected_by
from placed as p
left join corrected as c on c.remark_id = p.remark_id
