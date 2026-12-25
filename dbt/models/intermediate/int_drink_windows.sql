-- The drinking window of every wine: ready, peak starts, peak ends, drink by. The owner's peak years come first, then what
-- others published for this wine and vintage, then the window computed here.
-- Computed from the ageing curve of its appellation, else Vivino's window for the same vintage, else the curve of its
-- main stated grape, of the blend its label names, of the main grape in the rules of its place, or of its colour
-- (int_wine_styles). A curve is moved by the vintage chart, but never to before the vintage. Peak years the owner
-- states replace those of the next best window, and its ends give way just enough to stay in order.
-- Nothing is computed for a wine whose colour is not known: every curve is that of a colour.
with known as (
    select
        c.wine_id,
        c.vintage,
        t.appellation_id is not null and t.colour is not null and c.vintage is not null as is_described,
        c.peak_start as stated_start,
        c.peak_end as stated_end,
        c.window_override_reason,
        s.curve,
        s.whose_years,
        [v.window_start, v.window_start, v.window_end, v.window_end] as vivino_window,
        m.shift_years,
        m.note as chart_note,
        case when p.why_unused is null then p.span end as published_window,
        p.why_unused,
        p.published_by,
        p.said as published_as,
        case
            when c.vintage is null or t.colour is null then 'none'
            when s.place_has_a_curve then 'appellation'
            when v.window_start is not null then 'vivino'
            else coalesce(s.curve_source, 'none')
        end as computed_source
    from {{ ref('int_wine_claims') }} as c
    inner join {{ ref('int_wine_traits') }} as t on t.wine_id = c.wine_id
    inner join {{ ref('int_wine_styles') }} as s on s.wine_id = c.wine_id
    left join {{ ref('int_vivino_matches') }} as v on v.wine_id = c.wine_id
    left join {{ ref('int_published_windows') }} as p on p.wine_id = c.wine_id
    left join {{ staged('vintage_shifts') }} as m
        on m.appellation_id = t.appellation_id and m.colour = t.colour and m.vintage = c.vintage
),

computed as (
    select
        *,
        computed_source not in ('vivino', 'none') as on_curve,
        case when on_curve then coalesce(shift_years, 0) else 0 end as vintage_shift_years,
        case
            when on_curve then [greatest(vintage, vintage + years + vintage_shift_years) for years in curve]
            when computed_source = 'vivino' then vivino_window
        end as computed_window
    from known
),

settled as (
    select
        *,
        coalesce(published_window, computed_window) as next_best,
        -- One stated end is only usable next to another's other end.
        coalesce(stated_start, stated_end) is not null
            and (next_best is not null or (stated_start is not null and stated_end is not null)) as is_override,
        case when is_override then coalesce(stated_start, least(next_best[2], stated_end)) else next_best[2] end as peak_start,
        case when is_override then coalesce(stated_end, greatest(next_best[3], stated_start)) else next_best[3] end as peak_end
    from computed
)

select
    wine_id,
    -- least and greatest pass over a null, so without another window the peak years are the window.
    least(next_best[1], peak_start) as drink_from,
    peak_start,
    peak_end,
    greatest(next_best[4], peak_end) as drink_by,
    case
        when is_override then 'owner_override'
        when published_window is not null then 'published'
        else computed_source
    end as window_source,
    computed_window[2] as computed_peak_start,
    computed_window[3] as computed_peak_end,
    vintage_shift_years,
    window_override_reason,
    -- Which years are not the owner's own, null without a window: under an owner's peak, the outer years may still come
    -- from a published window or the curve.
    case when window_source != 'none' then stated_start is null or coalesce(next_best[1] < stated_start, false) end
        as drink_from_is_estimate,
    case when window_source != 'none' then stated_start is null end as peak_start_is_estimate,
    case when window_source != 'none' then stated_end is null end as peak_end_is_estimate,
    case when window_source != 'none' then stated_end is null or coalesce(next_best[4] > stated_end, false) end
        as drink_by_is_estimate,
    drink_from_is_estimate or peak_start_is_estimate or peak_end_is_estimate or drink_by_is_estimate as has_estimates,
    if(is_override, 'The other years', 'The years') || ' are those of ' as such_years,
    case when has_estimates and published_window is null and computed_source = 'grape' then such_years || whose_years end
        as grape_note,
    -- For a list. window_note says who gave which years, and on which page.
    case when has_estimates and published_window is not null then such_years || published_by || '.' end as published_note,
    nullif(concat_ws(
        ' ',
        coalesce(
            -- Their own words, as they are; with a full stop only when a sentence follows.
            if(
                coalesce(grape_note, published_as) is null,
                window_override_reason,
                regexp_replace(window_override_reason, '([^.!?])$', '\1.')
            ),
            case when on_curve and published_window is null then chart_note end
        ),
        grape_note,
        -- Named also where they don't count, or the answer would keep them from the owner.
        case
            when published_note is not null then 'Published: '
            when why_unused is not null then 'Published, but not used, because ' || why_unused || ': '
            else 'Published, beside the owner''s years, which stand: '
        end || published_as || '.',
        -- Theirs count, and whoever reads it is told that the next best are other years.
        case
            when published_note is not null and [computed_window[1], computed_window[4]] != [published_window[1], published_window[4]]
                then if(computed_source = 'vivino', 'Vivino has ', 'Worked out here it would be ')
                    || computed_window[1] || ' to ' || computed_window[4] || '.'
        end
    ), '') as window_note,
    -- The one peak year still to be asked for, when the owner gave the other and nothing else tells it.
    case
        when next_best is not null or coalesce(stated_start, stated_end) is null then null
        when stated_end is null then 'last'
        when stated_start is null then 'first'
    end as missing_peak_year,
    coalesce(stated_start, stated_end) as a_stated_peak_year,
    -- Place, colour and vintage are known, and still nothing covers it.
    is_described and window_source = 'none' and missing_peak_year is null as lacks_a_curve
from settled
