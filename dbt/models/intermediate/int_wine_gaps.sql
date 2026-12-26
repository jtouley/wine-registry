-- What is still to be asked about each wine, and what it goes without until then. One row per wine.
-- mart_cellar_current (needs_review) and mart_review_queue both read the questions from here. Working them out twice let
-- them disagree about an ordinary bottle, and then the contract refused every table.
select
    w.wine_id,
    concat_ws(
        ' and ',
        case
            when w.structure_basis = 'unknown' then 'no structure'
            when w.{{ axes() | join(" + w.") }} is null then 'only a part of its structure'
        end,
        case
            when d.window_source = 'none' and w.vintage_status in ('stated', 'unknown') then 'no drinking window'
        end
    ) as lacking,
    -- A stated grape that is not known is asked about before one that nobody stated, and that one only when the wine
    -- isn't asked for its appellation or its colour first.
    case
        when not w.lacks_grape or lacking = '' then null
        when w.unknown_grapes <> [] then 'unknown_grape'
        when w.appellation_id is not null and w.colour is not null then 'grape_not_stated'
    end as grape_question,
    -- The kinds of mart_review_queue that block the enrichment. A grape is asked for instead of the curve or the other
    -- peak year, which it may bring.
    list_filter(
        [
            case when w.appellation_id is null then 'unmatched_appellation' end,
            case when w.vintage_status = 'unknown' then 'unknown_vintage' end,
            -- A colour that is only likely is still worth a look.
            case when w.colour is null or starts_with(w.colour_basis, 'likely') then 'unknown_colour' end,
            grape_question,
            case when d.lacks_a_curve and grape_question is null then 'no_ageing_curve' end,
            case when d.missing_peak_year is not null and grape_question is null then 'missing_peak_year' end
        ],
        lambda kind: kind is not null
    ) as questions
from {{ ref('int_wine_enriched') }} as w
inner join {{ ref('int_drink_windows') }} as d on w.wine_id = d.wine_id
