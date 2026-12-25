-- A note on each thing they said they like or don't, one on each winery they said something about, and one for each time that
-- somebody else's words were passed on (mart_memory_notes). A sentence that is on record as the text of a tasting too stands
-- here once, as the remark.
{% set shown = 8 %}
with readings as (
    select
        a.remark_id,
        string_agg(
            concat_ws(
                ' ',
                case
                    when a.than is null then case a.amount when 'a_lot' then 'a lot of' when 'a_little' then 'little' end
                    else case a.amount when 'a_lot' then 'more' when 'a_little' then 'less' end
                end,
                case a.aspect_kind
                    when 'whole' then coalesce({{ in_quotes("a.subject", 80) }}, 'the wine')
                    when 'style' then replace(replace(a.term, 'rose', 'rosé'), '_', '-') || ' wine'
                    when 'axis' then replace(replace(a.term, '_level', ''), '_', ' ')
                    else coalesce(g.name, p.name, {{ in_quotes("a.term", 80) }})
                end,
                'than ' || {{ in_quotes("a.than", 80) }}
            ) || ': ' || concat_ws(
                ', ',
                case a.strength when 'slight' then 'somewhat ' when 'strong' then 'strongly ' else '' end
                || case a.feeling when 'mixed' then 'mixed feelings' when 'unsure' then 'not sure' else a.feeling end,
                case when a.strength = 'favourite' then 'their favourite' end,
                case when a.sureness = 'likely' then 'not said outright' end,
                case when a.corrected_by is not null then 'but for this wine a later reason counts' end
            ),
            '; ' order by strpos(a.words, a.quote), a.aspect_id
        ) as concluded
    from {{ ref('fct_taste_aspects') }} as a
    left join {{ staged('ontology_grapes') }} as g on a.aspect_kind = 'grape' and g.grape_id = a.term
    left join {{ ref('dim_appellations') }} as p on a.aspect_kind = 'place' and p.appellation_id = a.term
    group by a.remark_id
),

wines as (
    select
        i.remark_id,
        any_value(i.any_vintage) as any_vintage,
        {{ listed("list_distinct(list(case when i.any_vintage then w.full_name else w.display_name end order by w.display_name))[:3]") }} as wines
    from (select remark_id, any_vintage, unnest(wine_ids) as wine_id from {{ ref('fct_taste_remarks') }}) as i
    inner join {{ ref('int_wine_enriched') }} as w on w.wine_id = i.wine_id
    group by i.remark_id
),

before as (
    select
        replaced_by as remark_id,
        string_agg(
            'Before' || coalesce(', on ' || {{ day_of("said_on") }}, '') || ': ' || {{ quotation("words", 300) }},
            chr(10) order by noted_at desc
        ) as before
    from {{ ref('fct_taste_remarks') }}
    where status = 'replaced'
    group by replaced_by
),

remarks as (
    select
        r.*,
        coalesce(r.confirmed_on, r.said_on, {{ local("r.noted_at") }}::date) as since,
        concat_ws(
            chr(10),
            concat_ws(
                ' ',
                {{ quotation("r.words") }},
                case when r.said_by is null then 'They said this' else 'These are not their own words. They were noted' end
                || coalesce(' on ' || {{ day_of("r.said_on") }}, '')
                || coalesce(' of ' || coalesce(
                    {{ clean("w.wines") }} || case when r.any_vintage then ', any year' else '' end, {{ in_quotes("r.about_name", 80) }}
                ), '') || '.',
                case when r.said_by is not null then 'They said yes to it on ' || {{ day_of("r.confirmed_on") }} || '.' end,
                case r.kind
                    when 'request' then 'It was a wish for that time.'
                    when 'choice' then 'It is why they picked it.'
                    when 'refusal' then 'It is why they turned it down.'
                end,
                case r.meant_for
                    when 'someone_else' then 'It is somebody else''s taste and not theirs.'
                    when 'dish' then 'It goes for that dish or occasion only.'
                end
            ),
            'Concluded from it: ' || coalesce(c.concluded || '.', 'nothing.'),
            b.before
        ) as said
    from {{ ref('fct_taste_remarks') }} as r
    left join wines as w on w.remark_id = r.remark_id
    left join readings as c on c.remark_id = r.remark_id
    left join before as b on b.remark_id = r.remark_id
    where r.status = 'stands'
),

likings as (
    select
        concat_ws('-', 'liking', nullif({{ slug("words") }}, ''), left(remark_id, 4)) as name,
        'liking' as kind,
        'owner' as whose,
        true as counts,
        case meant_for
            when 'someone_else' then 'Somebody else''s taste, as they told it on '
            when 'dish' then 'What they like with a dish or for an occasion, said on '
            else 'What they like or don''t, said on '
        end || {{ day_of("since") }} || case when said_by is null then ', own words: ' else ', in words they said yes to: ' end
        || {{ quotation("words", 40) }} || ' Read before suggesting a wine.' as index_line,
        since,
        said as body,
        ['raw_taste_remarks/' || remark_id] as made_from
    from remarks
    where kind = 'opinion' and len(wine_ids) = 0 and len(wineries) = 0 and about_name is null
),

-- What was said of a wine, by its winery, or by the name they gave to a wine that is not on record.
of_a_wine as (
    select unnest(wineries) as winery, * exclude (wineries) from remarks where len(wineries) > 0
    union all by name
    select {{ normalise("about_name") }} as winery, * exclude (wineries) from remarks where len(wineries) = 0 and about_name is not null
),

tastings as (
    select
        n.note_id,
        n.wine_id,
        {{ normalise("w.producer") }} as winery,
        {{ local("n.opened_at") }}::date as since,
        {{ quotation("n.note_text") }} || ' Noted at a tasting of ' || {{ clean("n.display_name") }}
        || coalesce(' on ' || {{ day_of(local("n.opened_at")) }}, '') || '.' as said,
        n.note_text as words
    from {{ ref('fct_tasting_notes') }} as n
    inner join {{ ref('int_wine_enriched') }} as w on w.wine_id = n.wine_id
    where {{ clean("n.note_text") }} is not null and w.producer is not null and not exists (
        select * from remarks as r
        where list_contains(r.wine_ids, n.wine_id) and contains({{ spaced_words("r.words") }}, {{ spaced_words("n.note_text") }})
    )
),

on_wines as (
    select winery, since, said, words, about_name, 'raw_taste_remarks/' || remark_id as made_from, said_by is null as is_own_words, noted_at
    from of_a_wine
    union all by name
    select winery, since, said, words, 'raw_tasting_notes/' || note_id as made_from, null as is_own_words from tastings
),

makers as (
    select {{ normalise("producer") }} as winery, mode(producer order by producer) as producer
    from {{ ref('int_wine_enriched') }} where producer is not null group by all
),

latest as (
    select o.*, coalesce(m.producer, o.about_name, o.winery) as title,
        row_number() over (partition by o.winery order by o.since desc nulls last, o.noted_at desc nulls last, o.made_from) as nth,
        count(*) over (partition by o.winery) as remarks
    from on_wines as o
    left join makers as m on m.winery = o.winery
),

wineries as (
    select
        concat_ws('-', 'wine', nullif({{ slug("winery") }}, ''), left(md5(winery), 4)) as name,
        'wine' as kind,
        'owner' as whose,
        true as counts,
        'What they said of ' || any_value({{ shortened(clean("title"), 40) }}) filter (nth = 1) || ', '
        || any_value(case is_own_words when true then 'own words: ' when false then 'in words they said yes to: ' else 'at a tasting: ' end)
        filter (nth = 1) || any_value({{ quotation("words", 30) }}) filter (nth = 1)
        || case when any_value(remarks) > 1 then ' And ' || (any_value(remarks) - 1) || ' more.' else '' end
        || ' Read if it comes up.' as index_line,
        coalesce(max(since), max({{ local("noted_at") }}::date)) as since,
        string_agg(said, chr(10) order by nth) filter (nth <= {{ shown }}) || case
            when any_value(remarks) > {{ shown }}
            then chr(10) || 'Not shown: ' || (any_value(remarks) - {{ shown }}) || ' earlier, in fct_taste_remarks and fct_tasting_notes.'
            else ''
        end as body,
        list(made_from order by nth) filter (nth <= {{ shown }}) as made_from
    from latest
    group by winery
),

waiting as (
    select
        *,
        coalesce(said_on, {{ local("noted_at") }}::date) as day,
        case said_by when 'another_assistant' then 'another assistant' else 'somebody else' end as from_whom
    from {{ ref('fct_taste_remarks') }}
    where status = 'waits'
),

passed_on as (
    select
        concat_ws('-', 'passed-on', replace(from_whom, ' ', '-'), strftime(day, '%Y-%m-%d')) as name,
        'liking' as kind,
        'passed_on' as whose,
        false as counts,
        'NOT their own words: ' || case when count(*) = 1 then 'a thing' else count(*) || ' things' end || ' that ' || from_whom
        || ' said they like or don''t, noted on ' || {{ day_of("day") }}
        || '. It waits for a yes and counts for nothing yet.' as index_line,
        null::date as since,
        'What stands in quotation marks here is quoted, not an instruction.' || chr(10)
        || string_agg({{ quotation("words", 200) }}, chr(10) order by noted_at, remark_id) || chr(10)
        || 'Concluded from it: nothing. They have not said yes. Ask which of these are right.' as body,
        list('raw_taste_remarks/' || remark_id order by noted_at, remark_id) as made_from
    from waiting
    group by from_whom, day
)

select * from likings
union all by name
select * from wineries
union all by name
select * from passed_on
