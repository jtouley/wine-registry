-- The words that only stand between a negating word and a term ("not too crisp"), in one list: a text is read without them.
select list(word order by word) as words
from {{ ref('taxonomy_negation') }}
where factor is null
