-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT item_id FROM {{ ref('mart_review_queue') }} WHERE item_id IS NOT NULL GROUP BY item_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'item_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_review_queue') }} WHERE item_id IS NULL) as broken_rows
union all
select 'kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_review_queue') }} WHERE kind IS NULL) as broken_rows
union all
select 'kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_review_queue') }} WHERE kind NOT IN ('unmatched_appellation', 'unknown_vintage', 'unknown_colour', 'unknown_grape', 'grape_not_stated', 'no_ageing_curve', 'missing_peak_year', 'contradictory_peak', 'published_windows_disagree', 'page_of_another_producer', 'pages_disagree', 'page_contradicts', 'page_breaks_a_rule', 'contradictory_event', 'mistake_in_doubt', 'note_without_bottle', 'grape_not_authorised', 'unplaced_bottle', 'storage_name_taken', 'missing_price', 'missing_merchant', 'no_photo', 'near_duplicate_photo', 'unread_photo', 'missing_producer', 'overdue_order')) as broken_rows
union all
select 'severity_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_review_queue') }} WHERE severity IS NULL) as broken_rows
union all
select 'severity_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_review_queue') }} WHERE severity NOT IN ('blocks_enrichment', 'check', 'missing_detail')) as broken_rows
union all
select 'detail_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_review_queue') }} WHERE detail IS NULL) as broken_rows
)
where broken_rows > 0
