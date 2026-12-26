-- What each review and each page can say of a wine: of itself, of its maker or of its kind (macros/portrait.sql).
{{ portrait_evidence(
    ref('int_portrait_house'), ref('int_review_words'), ref('int_portrait_subjects'), ref('int_page_evidence')
) }}
