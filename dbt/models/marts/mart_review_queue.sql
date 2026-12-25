with bottles as (
    select * from {{ ref('mart_cellar_current') }}
),

-- Wines a bottle is known to be now, or was to the last: one the owner re-identified is not asked about again. One on
-- order is among them; one whose order came to nothing is not.
known as (
    select *
    from {{ ref('int_wine_gaps') }}
    where wine_id in (
        select wine_id from {{ ref('int_bottle_states') }} where is_current and status not in ('cancelled', 'arrived_broken')
    )
),

-- Those with a bottle left in the cellar. Nobody can look at the label of the others any more.
wines as (
    select * from known where wine_id in (select wine_id from bottles)
),

-- Stated grapes that are not in the list of the place, where that is whole. A list with gaps says nothing of a grape that
-- isn't in it, and an American viticultural area has none.
odd_grapes as (
    select w.wine_id, o.name as grape, n.name as place_name
    from wines as w
    inner join {{ ref('dim_appellations') }} as n on n.appellation_id = w.appellation_id
    cross join unnest(w.grapes) as s (grape_id)
    inner join {{ staged('ontology_grapes') }} as o on o.grape_id = s.grape_id
    where
        w.grapes_basis = 'stated' and n.prescribed_is_complete and not o.is_blend
        and not list_contains(n.prescribed_grapes, s.grape_id)
        and not exists (
            select *
            from {{ staged('ontology_short_names') }} as m
            where m.grape_id = s.grape_id and list_contains(n.prescribed_grapes, m.may_mean)
        )
),

-- Where pages say something else than the owner or the label. A page may name more grapes than these, but not leave out one of
-- them, and a place inside theirs, or around it, is no other place.
page_contradictions as (
    select
        w.wine_id,
        f.page,
        case f.fact
            when 'colour' then case
                when w.colour_basis in ('stated', 'label', 'appellation') and f.said <> w.colour
                    then 'the colour ' || f.said || ', on record ' || w.colour
                -- Then the grapes on record are those of another colour, or it would count (int_wine_traits).
                when w.colour_basis in ('grape', 'unknown') and not f.is_disputed
                    then 'the colour ' || f.said || ', on record ' || array_to_string(w.grapes, ', ')
            end
            when 'abv' then case
                when abs(try_cast(f.said as double) - w.abv) > {{ var("web_facts")["abv_may_differ"] }}
                    then f.said || ' % alcohol, on record ' || w.abv || ' %'
            end
            when 'grapes' then case
                when f.knows_all_grapes and w.grapes <> [] and not list_has_all(map_keys(f.shares), w.grapes)
                    then 'the grapes ' || f.said || ', on record ' || array_to_string(w.grapes, ', ')
            end
        end as otherwise
    from wines as w
    inner join {{ ref('int_page_facts') }} as f on f.wine_id = w.wine_id
    union all by name
    select w.wine_id, f.contradicted_by_page.page, f.contradicted_by_page.otherwise
    from wines as w
    inner join {{ ref('int_wine_facts') }} as f on f.wine_id = w.wine_id
    union all by name
    select w.wine_id, p.page, array_to_string(f.otherwise, ' and ') || ', so nothing of it is used' as otherwise
    from wines as w
    inner join {{ ref('int_page_fit') }} as f on f.wine_id = w.wine_id and f.otherwise <> []
    inner join (
        select distinct finding_id, {{ clean("publisher") }} || ', ' || url as page from {{ ref('int_page_makers') }}
    ) as p on p.finding_id = f.finding_id
),

-- Where pages contradict each other about what nobody else states.
page_disputes as (
    select f.wine_id, f.fact, string_agg(f.said || ' (' || f.page || ')', ' or ' order by f.page) as said
    from {{ ref('int_page_facts') }} as f
    inner join wines as w on w.wine_id = f.wine_id
    where
        f.is_disputed
        and case f.fact
            when 'cuvee' then true
            when 'producer' then w.producer is null
            when 'appellation_label' then w.appellation_label is null
            when 'colour' then w.colour_basis in ('grape', 'unknown')
            when 'abv' then w.abv is null
            when 'grapes' then w.grapes = [] and w.unknown_grapes = []
            when 'grape_shares' then w.grapes <> [] and w.grape_shares is null
        end
    group by f.wine_id, f.fact
),

-- Lines about pages that break a rule of today (ingest/page_rules.py) or speak of another year than the one on record, until the
-- page is read again. What was brought in one call is microseconds apart, and is one reading.
pages_refused as (
    select
        p.finding_id, any_value(p.wine_id) as wine_id, any_value(coalesce(w.display_name, p.wine_name)) as name,
        arg_max({{ clean("p.publisher") }} || ', ' || p.url, p.recorded_at) as page,
        string_agg(distinct coalesce(r.reason, 'It is not of the year on record.'), ' ' order by 1) as reasons
    from {{ ref('raw_web_facts') }} as p
    left join {{ staged('web_facts_refused') }} as r on r.reading_id = p.reading_id
    left join wines as w on w.wine_id = p.wine_id
    where
        p.read_as = 'page' and p.about in ('this_wine', 'any_vintage') and p.taken_back is not true
        and (p.wine_id is null or w.wine_id is not null)
        and (
            r.reason is not null
            or (p.about = 'this_wine' and p.wine_id is not null and p.page_vintage is distinct from w.vintage)
        )
        and not exists (
            select *
            from {{ ref('raw_web_facts') }} as again
            where
                again.finding_id = p.finding_id and again.read_as = 'page' and again.taken_back is not true
                and again.recorded_at > p.recorded_at + interval 1 second
                and again.reading_id not in (select reading_id from {{ staged('web_facts_refused') }})
        )
    group by p.finding_id
),

-- The bottle a photo belongs to, when it is only one.
photo_bottles as (
    select photo_sha256, any_value(bottle_id) as bottle_id, any_value(wine_id) as wine_id
    from {{ ref('int_bottle_states') }}
    where is_current
    group by photo_sha256
    having count(*) = 1
),

-- Nothing is asked about a bottle that was entered by mistake, nor about a photo that is of no bottle: it led only to
-- such a one, or to a wine that never was in the cellar.
mistakes as (
    select bottle_id from {{ ref('raw_bottle_events') }} where event_type = 'entered_by_mistake'
),

-- One computer took the bottle back, and what another one wrote after that says that it was drunk, or that it arrived.
mistakes_in_doubt as (
    select m.bottle_id, m.wine_id, string_agg(l.what, ', ' order by l.recorded_at, l.what) as entries
    from (
        select
            bottle_id,
            max(wine_id) as wine_id,
            max(recorded_at) filter (where event_type = 'entered_by_mistake') as taken_back_at
        from {{ ref('raw_bottle_events') }}
        where bottle_id in (select bottle_id from mistakes)
        group by bottle_id
    ) as m
    inner join (
        select bottle_id, recorded_at, event_type as what
        from {{ ref('raw_bottle_events') }}
        where event_type in ('acquired', 'opened', 'consumed', 'gifted', 'corked', 'flawed_premox', 'flawed_other')
        union all by name
        select bottle_id, recorded_at, 'a tasting' as what
        from {{ ref('raw_tasting_notes') }}
        where taken_back is not true
    ) as l on l.bottle_id = m.bottle_id and l.recorded_at > m.taken_back_at
    group by m.bottle_id, m.wine_id
),

-- Photos of wines they drank that added no bottle, of which something was recorded. One that came with one more remark is
-- on no tasting: that one has a photo of its own, or none.
photos_of_a_drink as (
    select photo_sha256
    from {{ ref('raw_label_purposes') }}
    group by photo_sha256
    having bool_and(purpose in ('past', 'elsewhere', 'drinking'))
    intersect
    (
        select photo_sha256 from {{ ref('raw_wine_records') }}
        union
        select photo_sha256 from {{ ref('raw_bottle_events') }}
    )
    except
    select photo_sha256 from {{ ref('raw_bottle_events') }} where event_type = 'acquired'
),

photos_of_no_bottle as (
    select photo_sha256 from {{ ref('raw_tasting_notes') }} where photo_sha256 is not null and bottle_id is null
    union
    select photo_sha256 from photos_of_a_drink
    union
    select photo_sha256
    from {{ ref('raw_bottle_events') }}
    where photo_sha256 is not null and bottle_id in (select bottle_id from mistakes)
    except
    select photo_sha256
    from {{ ref('raw_bottle_events') }}
    where bottle_id not in (select bottle_id from mistakes)
),

-- Photos of bottles, now or before, whose wines have no bottle left.
photos_of_the_gone as (
    select linked.photo_sha256
    from (select distinct photo_sha256, bottle_id from {{ ref('int_bottle_states') }}) as linked
    inner join {{ ref('int_bottle_states') }} as b on b.bottle_id = linked.bottle_id and b.is_current
    left join (select distinct wine_id from bottles) as here on here.wine_id = b.wine_id
    where linked.photo_sha256 is not null
    group by linked.photo_sha256
    having count(here.wine_id) = 0
),

photo_labels as (
    select
        photo_sha256,
        string_agg(concat_ws(' ', vintage, producer, appellation_label, cuvee), '; ' order by label_number)
            filter (where not_wine is null) as labels,
        bool_and(not_wine is not null) as shows_no_wine
    from {{ ref('stg_extractions') }}
    group by photo_sha256
),

photos as (
    select
        p.*,
        b.bottle_id,
        b.wine_id,
        nullif(l.labels, '') as labels,
        coalesce(l.shows_no_wine, false) as shows_no_wine,
        p.photo_sha256 in (select photo_sha256 from photos_of_the_gone) as is_of_the_gone,
        coalesce(p.near_duplicate_of in (select photo_sha256 from photos_of_the_gone), false) as is_like_the_gone
    from {{ ref('stg_photos') }} as p
    left join photo_bottles as b on b.photo_sha256 = p.photo_sha256
    left join photo_labels as l on l.photo_sha256 = p.photo_sha256
    where p.photo_sha256 not in (select photo_sha256 from photos_of_no_bottle)
),

-- What was recorded of a photo, and of which of its labels. The number counts for the reading on record: an earlier one
-- had its own. Null is a photo that was sent as one of a bottle, so all that is on it is of that bottle.
recorded_of_photos as (
    select photo_sha256, photo_label, recorded_at, photo_label is null as is_of_the_whole from {{ ref('raw_bottle_events') }}
    union all
    select photo_sha256, photo_label, recorded_at, false as is_of_the_whole from {{ ref('raw_wine_records') }}
),

-- Labels without a producer, of a wine the owner has, had or drank: no wine was recorded for them. Once somebody said who
-- made it, or which bottle or tasting it is of, an event, a tasting or a statement about a wine names the label.
nameless as (
    select
        l.photo_sha256,
        string_agg(nullif(concat_ws(' ', l.vintage, l.appellation_label, l.cuvee), ''), '; ' order by l.label_number) as labels
    from {{ ref('stg_extractions') }} as l
    inner join {{ ref('raw_bottle_photos') }} as f on f.photo_sha256 = l.photo_sha256
    inner join {{ ref('raw_label_purposes') }} as p
        on p.photo_sha256 = l.photo_sha256 and p.photo_label = l.label_number and p.purpose not in ('looking', 'ordered')
    where
        l.producer is null and l.not_wine is null
        and not exists (
            select *
            from recorded_of_photos as r
            where
                r.photo_sha256 = l.photo_sha256
                and (r.is_of_the_whole or (r.photo_label = l.label_number and r.recorded_at > f.ingested_at))
        )
    group by l.photo_sha256
),

-- Events that contradict others of the same bottle, one row per bottle.
contradictions as (
    select
        e.bottle_id,
        any_value(coalesce(b.wine_id, e.wine_id)) as wine_id,
        bool_or(e.contradiction = 'never_acquired') as was_never_acquired,
        any_value(e.settled_type) filter (where e.contradiction = 'settled_otherwise' and e.event_type <> e.settled_type) as disputed,
        bool_or(e.contradiction = 'before_it_arrived') as has_not_arrived,
        bool_and(e.is_possible) as counts,
        string_agg(
            replace(e.event_type, '_', ' ') || ' on ' || coalesce({{ minute('e.occurred_at') }}, 'a day nobody named')
            || case e.contradiction
                when 'after_the_end' then ', after it was ' || replace(e.end_type, '_', ' ') || ' on '
                    || coalesce({{ minute('e.end_at') }}, 'a day nobody named')
                when 'acquired_again' then ', though it was acquired before'
                when 'ordered_again' then ', though it was ordered before'
                when 'never_ordered' then ', though it was never on order'
                when 'before_it_arrived' then ', though it has not arrived'
                when 'settled_otherwise' then ', though it ' || {{ order_came_to('e.settled_type') }} || ' on '
                    || coalesce({{ minute('e.settled_at') }}, 'a day nobody named')
                when 'before_it_was_ordered' then ', before it was ordered on ' || {{ minute('e.ordered_at') }}
                when 'before_it_was_acquired' then ', before it was acquired on ' || {{ minute('e.acquired_at') }}
                else ''
            end
            || ' (event_id ' || e.event_id || ')',
            '; ' order by e.place
        ) as said
    from {{ ref('int_bottle_events') }} as e
    left join {{ ref('int_bottle_states') }} as b on b.bottle_id = e.bottle_id and b.is_current
    where e.contradiction is not null
    group by e.bottle_id
),

-- The last day on which an order may still come, as exactly as somebody said it: of a year or a month its end.
awaited as (
    select
        b.*,
        w.display_name,
        case length(b.expected_arrival)
            when 4 then last_day(try_cast(b.expected_arrival || '-12-01' as date))
            when 7 then last_day(try_cast(b.expected_arrival || '-01' as date))
            else try_cast(b.expected_arrival as date)
        end as expected_by
    from {{ ref('int_bottle_states') }} as b
    left join {{ ref('int_wine_enriched') }} as w on w.wine_id = b.wine_id
    where b.is_current and b.status = 'on_order'
),

items as (
    select
        'unmatched_appellation' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        null as bottle_id,
        null as photo_sha256,
        null as order_id,
        case
            when appellation_label is null then display_name || ' has no appellation on record.'
            else '"' || appellation_label || '" (' || display_name || ') is not an appellation the ontology knows.'
        end as detail
    from known
    -- A name the ontology lacks can be added to it without the bottle, and puts the wine in dim_wines.
    where
        list_contains(questions, 'unmatched_appellation') and (appellation_label is not null or wine_id in (select wine_id from wines))
    union all by name
    select
        'unknown_vintage' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        display_name || ' has neither a vintage nor NV on record, so '
        || case
            when window_source = 'none' then 'it has no drinking window.'
            else 'the peak years the owner stated cannot be compared with an ageing curve.'
        end as detail
    from wines
    where list_contains(questions, 'unknown_vintage')
    union all by name
    select
        'unknown_colour' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'The colour of ' || display_name || ' is not on record, and its label does not tell'
        || case
            when len(place_colours) > 1
                then ': ' || place_name || ' can be '
                    || replace(array_to_string(place_colours[:-2], ', ') || ' or ' || place_colours[-1], 'rose', 'rosé')
            when len(place_colours) = 1 then ': ' || place_name || ' makes only ' || place_colours[1] || ' wine, of other grapes'
            else ''
        end
        || '. Until it' || case when grapes_basis <> 'stated' then ' or the grape' else '' end || ' is stated, the wine has '
        || coalesce(nullif(lacking, ''), 'only what was stated for it') || '.' as detail
    from wines
    where list_contains(questions, 'unknown_colour')
    union all by name
    select
        'unknown_grape' as kind,
        case when list_contains(questions, 'unknown_grape') then 'blocks_enrichment' else 'check' end as severity,
        wine_id,
        {{ names_of('unknown_grapes') }} || ' (' || display_name || ') is not a grape the ontology knows'
        || case when list_contains(questions, 'unknown_grape') then ', so the wine has ' || lacking else '' end
        || '.' || coalesce(' ' || grape_note, '')
        || ' State the grape again as the label spells it, or add the name to the ontology.'
        || case
            when list_contains(questions, 'unknown_grape')
                then coalesce(' The ' || missing_peak_year || ' year of its peak would give a window too.', '')
            else ''
        end as detail
    from wines
    where unknown_grapes <> []
    union all by name
    select
        'grape_not_stated' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'Nobody stated the grape of ' || display_name || ' (' || replace(colour, 'rose', 'rosé') || '), and ' || place_name
        || ' does not tell it, so the wine has ' || lacking || '.'
        || coalesce(' The ' || missing_peak_year || ' year of its peak would give a window too.', '') as detail
    from wines
    where list_contains(questions, 'grape_not_stated')
    union all by name
    select
        'no_ageing_curve' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'No ageing curve covers ' || display_name || ' (' || case when is_sparkling then 'sparkling ' else '' end
        || replace(colour, 'rose', 'rosé') || '), so it has no drinking window. State the first and the last year of its peak.'
            as detail
    from wines
    where list_contains(questions, 'no_ageing_curve')
    union all by name
    select
        'missing_peak_year' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'The ' || missing_peak_year || ' year of the peak of ' || display_name || ' is missing: only '
        || a_stated_peak_year || ' was stated, as the ' || case missing_peak_year when 'last' then 'first' else 'last' end
        || ' year, and no ageing curve gives the other, so it has no drinking window.' as detail
    from wines
    where list_contains(questions, 'missing_peak_year')
    union all by name
    select
        'contradictory_peak' as kind,
        'check' as severity,
        w.wine_id,
        'The peak years stated for ' || w.display_name || ' contradict '
        || case when least(c.stated_peak_start, c.stated_peak_end) < c.vintage then 'its vintage' else 'each other' end || ': '
        || concat_ws(' and ', c.stated_peak_start || ' as the first', c.stated_peak_end || ' as the last') || '. Left out: '
        || concat_ws(
            ' and ',
            case when c.peak_start is null then c.stated_peak_start end,
            case when c.peak_end is null then c.stated_peak_end end
        )
        || '. State both years again.' as detail
    from wines as w
    inner join {{ ref('int_wine_claims') }} as c on c.wine_id = w.wine_id
    where c.peak_start is distinct from c.stated_peak_start or c.peak_end is distinct from c.stated_peak_end
    union all by name
    select
        'published_windows_disagree' as kind,
        'check' as severity,
        w.wine_id,
        case
            when p.why_unused is not null
                then 'The drinking windows published for ' || w.display_name || ' are not used, because ' || p.why_unused || ': '
            else 'The peak stated for ' || w.display_name || ', ' || d.peak_start || ' to ' || d.peak_end
                || ', lies outside every published drinking window. The owner''s years stand. Published: '
        end
        || p.said || '.' as detail
    from wines as w
    inner join {{ ref('int_published_windows') }} as p on p.wine_id = w.wine_id
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    where p.why_unused is not null or (d.window_source = 'owner_override' and (d.peak_end < p.span[1] or d.peak_start > p.span[4]))
    union all by name
    select
        'page_of_another_producer' as kind,
        'check' as severity,
        w.wine_id,
        'Nothing is used of what these pages say of ' || w.display_name || ', because they name '
        || case when w.producer is null then 'different producers' else 'another producer than ' || w.producer end || ': '
        || array_to_string(list_sort(list(distinct '"' || replace(p.maker, '"', '''') || '" (' || p.url || ')')), '; ')
        || '. Look at the label, and say who made it.' as detail
    from wines as w
    inner join {{ ref('int_page_makers') }} as p on p.wine_id = w.wine_id
    where p.is_of_another
    group by w.wine_id, w.display_name, w.producer
    union all by name
    select
        'pages_disagree' as kind,
        'check' as severity,
        w.wine_id,
        'Pages say different things about ' || w.display_name || ', so none of it is used. '
        || string_agg(
            case p.fact
                when 'appellation_label' then 'Place' when 'cuvee' then 'Name' when 'abv' then 'Alcohol, percent' when 'grape_shares' then 'Shares of the grapes'
                else upper(p.fact[1]) || p.fact[2:]
            end || ': ' || p.said, '; ' order by p.fact
        ) || '. Look at the label.' as detail
    from page_disputes as p
    inner join wines as w on w.wine_id = p.wine_id
    group by w.wine_id, w.display_name
    union all by name
    select
        'page_contradicts' as kind,
        'check' as severity,
        w.wine_id,
        'What is on record of ' || w.display_name || ' stands, but a page says otherwise: '
        || string_agg(p.otherwise || ' (' || p.page || ')', '; ' order by p.page, p.otherwise) || '. Look at the label.' as detail
    from page_contradictions as p
    inner join wines as w on w.wine_id = p.wine_id
    where p.otherwise is not null
    group by w.wine_id, w.display_name
    union all by name
    select
        'page_breaks_a_rule' as kind,
        'check' as severity,
        finding_id,
        wine_id,
        'A page about ' || name || ' was kept, and what it says is not used: ' || reasons || ' The page: ' || page || '.' as detail
    from pages_refused
    union all by name
    select
        'contradictory_event' as kind,
        'check' as severity,
        c.wine_id,
        c.bottle_id,
        coalesce(w.display_name, 'A bottle') || ' (bottle ' || c.bottle_id || ') is recorded as ' || c.said || '. '
        || case
            when c.was_never_acquired
                then 'It was never acquired, so it is left out of the cellar. Add its acquired event, or add these again with the right bottle_id'
            when c.disputed is not null
                then 'Did the bottle come? Until somebody says otherwise it ' || {{ order_came_to('c.disputed') }}
                    || ', and the rest is left out. Add the wrong event again as corrected to take it back'
            when c.has_not_arrived
                then 'What happens to a bottle that is not here is left out. Record that it arrived, or add these again with the right bottle_id'
            when c.counts then 'It counts all the same, but one of the dates is wrong. Add that event again with the right one'
            else 'What cannot have happened is left out. Add the wrong event again as it should have been, or as corrected to take it back'
        end
        || ', under the same event_id: of two lines with one id the later counts.' as detail
    from contradictions as c
    left join {{ ref('int_wine_enriched') }} as w on w.wine_id = c.wine_id
    union all by name
    select
        'mistake_in_doubt' as kind,
        'check' as severity,
        bottle_id,
        'Bottle ' || bottle_id || coalesce(' of ' || wine_id, '') || ' was taken back as entered by mistake, and this was written after that: '
        || entries || '. None of it counts. If there was such a bottle, bring it back with bring_back_bottle.' as detail
    from mistakes_in_doubt
    union all by name
    select
        'note_without_bottle' as kind,
        'check' as severity,
        bottle_id,
        'Bottle ' || bottle_id || ' is not on record, but has a tasting note, which is left out (note_id '
        || string_agg(note_id, ', ' order by note_id) || '). Add its acquired event, or add the note again with the right bottle_id,'
        || ' under the same note_id: of two lines with one id the later counts.' as detail
    from {{ ref('raw_tasting_notes') }}
    where
        taken_back is not true and bottle_id is not null  -- a note about a wine drunk elsewhere: null is not in an empty list either
        and bottle_id not in (select bottle_id from {{ ref('int_bottle_states') }})
        and bottle_id not in (select bottle_id from mistakes)
    group by bottle_id
    union all by name
    select
        'grape_not_authorised' as kind,
        'check' as severity,
        wine_id,
        any_value(w.display_name) || ': ' || string_agg(g.grape, ', ' order by g.grape)
        || ' is not in the EU register''s list of grapes for ' || any_value(g.place_name) || '.' as detail
    from odd_grapes as g
    inner join wines as w using (wine_id)
    group by wine_id
    union all by name
    select
        'unplaced_bottle' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no storage unit.' as detail
    from bottles
    where storage_unit is null
    union all by name
    select
        'storage_name_taken' as kind,
        'check' as severity,
        storage_unit,
        storage_unit || ' and ' || name_taken_by || ' were both named "' || stated_name || '". ' || name_taken_by
        || ' got the name last and has it; give ' || storage_unit || ' another one.' as detail
    from {{ ref('int_storage_units') }}
    where name_taken_by is not null
    union all by name
    select
        'missing_price' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no purchase price.' as detail
    from bottles
    where purchase_price_usd is null
    union all by name
    select
        'missing_merchant' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no shop.' as detail
    from bottles
    where merchant is null
    union all by name
    select
        'no_photo' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no photo.' as detail
    from bottles
    where photo_sha256 is null
    union all by name
    -- Two photos of a shelf or of a glass look alike without being the same bottle. The question matters while either of
    -- the two bottles is on record as being here.
    select
        'near_duplicate_photo' as kind,
        'check' as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        'The photo of ' || coalesce(labels, 'a bottle nobody could read') || ' looks like an earlier one ('
        || left(near_duplicate_of, 12) || '): the same bottle twice?' as detail
    from photos
    where
        near_duplicate_of is not null and near_duplicate_of not in (select photo_sha256 from photos_of_no_bottle)
        and photo_sha256 not in (select photo_sha256 from photos_of_a_drink)
        and photo_role not in ('shelf_scan', 'pour_color')
        and not shows_no_wine and not (is_of_the_gone and is_like_the_gone)
    union all by name
    select
        'unread_photo' as kind,
        case when extraction_status = 'skipped' then 'missing_detail' else 'check' end as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        case extraction_status
            when 'read' then coalesce(unread_bottles::varchar, 'Some') || ' of the bottles in this group photo had no label that could be read.'
            when 'illegible' then 'Nothing could be read in this ' || photo_role || ' photo.'
            when 'refused' then 'The model declined to read this ' || photo_role || ' photo.'
            when 'failed' then 'Reading this ' || photo_role || ' photo failed; it can be read again.'
            else 'This ' || photo_role || ' photo was not read.'
        end as detail
    from photos
    -- The bottles nobody could read are on no record, so they are asked about even when the others are gone.
    where
        (extraction_status <> 'read' and not is_of_the_gone)
        or (extraction_status = 'read' and photo_role = 'haul_group' and coalesce(unread_bottles, 1) > 0)
    union all by name
    select
        'missing_producer' as kind,
        'check' as severity,
        photo_sha256,
        'No producer could be read on the label of ' || coalesce(labels, 'a wine')
        || ', so no wine was recorded. Who made it? Send the photo again with the producer.' as detail
    from nameless
    union all by name
    select
        'overdue_order' as kind,
        'check' as severity,
        order_id,
        count(*) || case when count(*) = 1 then ' bottle' else ' bottles' end || ' on order'
        || coalesce(' from ' || any_value(merchant), '') || coalesce(' since ' || min(purchase_date), '') || ' ('
        || string_agg(distinct display_name, '; ' order by display_name) || ') should have come by ' || max(expected_by)
        || '. Did they? Record the arrival, a cancellation, or when it is expected now.' as detail
    from awaited
    group by order_id
    having max(expected_by) < date '{{ var("as_of") }}'
)

select
    kind || ':' || coalesce(photo_sha256, finding_id, bottle_id, order_id, wine_id, storage_unit) as item_id,
    kind,
    severity,
    wine_id,
    bottle_id,
    photo_sha256,
    order_id,
    detail
from items
