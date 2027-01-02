{% test dataforge_not_null(model, columns) %}
select *
from {{ model }}
where {% for column in columns %}{{ adapter.quote(column) }} is null{% if not loop.last %} or {% endif %}{% endfor %}
{% endtest %}

{% test dataforge_unique_combination(model, columns) %}
{%- set keys = [] -%}
{%- for column in columns -%}{%- do keys.append(adapter.quote(column)) -%}{%- endfor -%}
select {{ keys | join(', ') }}, count(*) as _n
from {{ model }}
group by {{ keys | join(', ') }}
having count(*) > 1
{% endtest %}

{% test dataforge_accepted_values(model, column, accepted) %}
select *
from {{ model }}
where {{ adapter.quote(column) }} is not null
  and cast({{ adapter.quote(column) }} as varchar) not in (
    {%- for value in accepted -%}'{{ value | string | replace("'", "''") }}'{% if not loop.last %}, {% endif %}{%- endfor -%}
  )
{% endtest %}

{% test dataforge_relationship(model, columns, to, to_columns) %}
select child.*
from {{ model }} as child
where {% for column in columns %}child.{{ adapter.quote(column) }} is not null and {% endfor %}not exists (
    select 1
    from {{ to }} as parent
    where {% for column in columns %}parent.{{ adapter.quote(to_columns[loop.index0]) }} = child.{{ adapter.quote(column) }}{% if not loop.last %} and {% endif %}{% endfor %}
)
{% endtest %}

{% test dataforge_expression_is_true(model, expression) %}
select *
from {{ model }}
where not ({{ expression }})
{% endtest %}

{% test dataforge_no_rows_match(model, condition) %}
select *
from {{ model }}
where {{ condition }}
{% endtest %}
