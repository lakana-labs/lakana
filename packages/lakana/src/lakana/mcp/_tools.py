"""The tools of the MCP server: the one registry.

The server, the contract snapshot (``docs/contract/mcp.json``) and the reference page
(``docs/site/reference/mcp-tools.md``) are all made from `TOOLS`. A tool's name, its parameters
and the fields of its answer are promised (``docs/site/reference/stability.md``).

The texts here are fixed. Nothing a table, a file or a person wrote ever becomes part of a tool's
description; it is returned in the fields of an answer only.
"""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lakana._models import (
    Environment,
    Graph,
    GraphEdge,
    JoinPaths,
    Page,
    SearchHit,
    Table,
    TableDefinitionFile,
    TableListItem,
    Term,
)
from lakana.client import Client
from lakana.mcp._answers import (
    Json,
    Part,
    Shown,
    document_answer,
    document_schema,
    list_answer,
    list_schema,
    parts_of,
    plain,
    shown,
)
from lakana.resources.graph import _column_node

MAX_ITEMS = 100
"""The most entries of one page."""

_EnvironmentName = Annotated[
    str, Field(min_length=1, description="The environment, such as dev; list_environments has them")
]
_TableName = Annotated[
    str, Field(min_length=1, description="The table's dotted name, such as gold.dim_store")
]
_Lang = Annotated[
    str | None,
    Field(
        description="Show labels and descriptions in this language, such as de or fr-CH; without "
        "it, in the language set in Lakana for whoever is signed in"
    ),
]
_Limit = Annotated[int, Field(ge=1, le=MAX_ITEMS, description="The most entries of the page")]
_Cursor = Annotated[
    str | None,
    Field(description="next_cursor of the previous page, sent with the same other arguments"),
]
_ModelKind = Annotated[
    str | None,
    Field(
        description="Only tables whose project declares this kind: fact, dimension, wide, staging "
        "or feature"
    ),
]
_Node = Annotated[
    str,
    Field(min_length=1, description="A table's dotted name, or the id of a node of an answer"),
]
_ColumnName = Annotated[
    str | None, Field(description="Ask about this column of the table that node names")
]


class Arguments(BaseModel):
    """The arguments of a tool; one it does not know is refused."""

    model_config = ConfigDict(extra="forbid")


class ListEnvironments(Arguments):
    """The arguments of ``list_environments``."""

    limit: _Limit = MAX_ITEMS
    cursor: _Cursor = None


class SearchCatalog(Arguments):
    """The arguments of ``search_catalog``."""

    environment: _EnvironmentName
    q: Annotated[
        str, Field(min_length=1, max_length=200, description="The text to find, ignoring case")
    ]
    kind: Annotated[
        str | None,
        Field(description="Only this kind of result: table, column, run, principal or term"),
    ] = None
    model_kind: _ModelKind = None
    lang: _Lang = None
    limit: _Limit = 20
    cursor: _Cursor = None


class ListTables(Arguments):
    """The arguments of ``list_tables``."""

    environment: _EnvironmentName
    namespace: Annotated[
        str | None,
        Field(description="Only this namespace and the ones beneath it, dotted, such as gold"),
    ] = None
    name: Annotated[
        str | None, Field(description="Only tables whose own name contains this text")
    ] = None
    model_kind: _ModelKind = None
    limit: _Limit = MAX_ITEMS
    cursor: _Cursor = None


class DescribeTable(Arguments):
    """The arguments of ``describe_table``."""

    environment: _EnvironmentName
    table: _TableName
    lang: _Lang = None
    cursor: _Cursor = None


class GetDefinition(Arguments):
    """The arguments of ``get_definition``."""

    environment: _EnvironmentName
    table: _TableName
    cursor: _Cursor = None


class ListTerms(Arguments):
    """The arguments of ``list_terms``."""

    environment: _EnvironmentName
    q: Annotated[
        str | None,
        Field(description="Only terms whose key, name, synonym or definition contains this text"),
    ] = None
    owner: Annotated[str | None, Field(description="Only terms with exactly this owner")] = None
    repository: Annotated[str | None, Field(description="Only terms this repository defines")] = (
        None
    )
    lang: _Lang = None
    limit: _Limit = MAX_ITEMS
    cursor: _Cursor = None


class GetLineage(Arguments):
    """The arguments of ``get_lineage``."""

    environment: _EnvironmentName
    node: _Node
    column: _ColumnName = None
    direction: Annotated[
        Literal["upstream", "downstream", "both"],
        Field(description="upstream is what feeds it, downstream what it feeds"),
    ] = "both"
    depth: Annotated[
        int | None,
        Field(ge=1, le=10, description="How many assets to cross; without it, the server's choice"),
    ] = None
    lang: _Lang = None
    limit: _Limit = MAX_ITEMS
    cursor: _Cursor = None


class GetImpact(Arguments):
    """The arguments of ``get_impact``."""

    environment: _EnvironmentName
    node: _Node
    column: _ColumnName = None
    key: Annotated[
        bool, Field(description="Ask about the table's declared key instead of the whole table")
    ] = False
    lang: _Lang = None
    limit: _Limit = MAX_ITEMS
    cursor: _Cursor = None


class FindJoinPath(Arguments):
    """The arguments of ``find_join_path``."""

    environment: _EnvironmentName
    from_table: Annotated[
        str, Field(min_length=1, description="The table to start from, such as gold.fact_sales")
    ]
    to_table: Annotated[
        str, Field(min_length=1, description="The table to reach, such as gold.dim_store")
    ]
    lang: _Lang = None
    cursor: _Cursor = None


@dataclass(frozen=True)
class Tool:
    """One tool of the server.

    Parameters
    ----------
    name
        Its name.
    title
        A short name for people.
    description
        What it answers and when to use it, for the agent and the reference.
    arguments
        The model of its arguments.
    answer
        The SDK's data class that the answer shows, or whose entries it lists.
    listed
        Whether the answer is a list of `answer`.
    fields
        The fields of `answer` that are shown. A field the SDK gains later is not, until it is
        named here: what is shown goes to the provider of the agent's model, and is promised.
    notes
        What an agent must know about single fields, by their dotted path: part of the answer's
        schema, and shown on the reference page instead of the SDK's text.
    run
        Asks Lakana and builds the answer; called with the client, the arguments and `fields`.
    read_only
        Whether it changes nothing.
    """

    name: str
    title: str
    description: str
    arguments: type[Arguments]
    answer: type
    listed: bool
    fields: Shown
    run: Callable[[Client, Any, Shown], Json]
    read_only: bool = True
    notes: Mapping[str, str] = dataclasses.field(default_factory=dict)

    def input_schema(self) -> Json:
        """Describe the arguments.

        Returns
        -------
        dict
            Their JSON schema, without the names and docstrings of the Python classes.
        """
        schema = self.arguments.model_json_schema()
        schema.pop("title", None)
        schema.pop("description", None)
        for argument in schema["properties"].values():
            argument.pop("title", None)
        return schema

    def output_schema(self) -> Json:
        """Describe the answer.

        Returns
        -------
        dict
            Its JSON schema.
        """
        schema = list_schema if self.listed else document_schema
        described = schema(self.answer, self.fields)
        for path, note in self.notes.items():
            place = described
            for name in path.split("."):
                place = place.get("items", place)["properties"][name]
            place["description"] = note
        return described


def _question(name: str, arguments: Arguments) -> list[object]:
    """Say what was asked, to tie a cursor to it.

    Parameters
    ----------
    name
        The tool's name.
    arguments
        Its arguments.

    Returns
    -------
    list
        The name and every argument that decides the answer.
    """
    return [name, arguments.model_dump(exclude={"cursor", "limit"})]


def _list_environments(client: Client, asked: ListEnvironments, fields: Shown) -> Json:
    """Run ``list_environments``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    return list_answer(
        lambda limit: client.environments.list(limit=limit, cursor=asked.cursor),
        asked.limit,
        fields,
    )


def _search_catalog(client: Client, asked: SearchCatalog, fields: Shown) -> Json:
    """Run ``search_catalog``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """

    def fetch(limit: int) -> Page[SearchHit]:
        found = client.search(
            asked.environment,
            asked.q,
            kind=asked.kind,
            model_kind=asked.model_kind,
            limit=limit,
            cursor=asked.cursor,
            lang=asked.lang,
        )
        return Page(found.results, found.next_cursor)

    return list_answer(fetch, asked.limit, fields)


def _list_tables(client: Client, asked: ListTables, fields: Shown) -> Json:
    """Run ``list_tables``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    return list_answer(
        lambda limit: client.catalog.list(
            environment=asked.environment,
            namespace=asked.namespace,
            name=asked.name,
            model_kind=asked.model_kind,
            limit=limit,
            cursor=asked.cursor,
        ),
        asked.limit,
        fields,
    )


def _describe_table(client: Client, asked: DescribeTable, fields: Shown) -> Json:
    """Run ``describe_table``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    head = plain(client.tables.get(asked.environment, asked.table, lang=asked.lang), fields)
    parts = parts_of(
        head,
        [
            ("columns",),
            ("model", "measures"),
            ("model", "references"),
            ("model", "checks"),
            ("terms",),
            ("references",),
            ("sql",),
        ],
    )
    question = _question("describe_table", asked)
    return document_answer(head, parts, question=question, cursor=asked.cursor)


def _get_definition(client: Client, asked: GetDefinition, fields: Shown) -> Json:
    """Run ``get_definition``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    head = plain(client.tables.definition_file(asked.environment, asked.table), fields)
    parts = parts_of(head, [("content",)])
    question = _question("get_definition", asked)
    return document_answer(head, parts, question=question, cursor=asked.cursor)


def _list_terms(client: Client, asked: ListTerms, fields: Shown) -> Json:
    """Run ``list_terms``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    return list_answer(
        lambda limit: client.terms.list(
            asked.environment,
            owner=asked.owner,
            repository=asked.repository,
            q=asked.q,
            lang=asked.lang,
            limit=limit,
            cursor=asked.cursor,
        ),
        asked.limit,
        fields,
    )


def _graph_parts(graph: Graph, fields: Shown) -> list[Part]:
    """Put a graph's nodes and edges in the order in which pages show them.

    Parameters
    ----------
    graph
        The whole graph.
    fields
        The fields to show.

    Returns
    -------
    list of Part
        Each node, then the edges that connect it to the nodes before it: an edge never comes
        before a node it touches.
    """
    order = {node.id: index for index, node in enumerate(graph.nodes)}
    last = len(graph.nodes) - 1
    edges: defaultdict[int, list[GraphEdge]] = defaultdict(list)
    for edge in graph.edges:
        edges[max(order.get(edge.source, last), order.get(edge.target, last))].append(edge)
    parts: list[Part] = []
    for index, node in enumerate(graph.nodes):
        parts.append(Part(("nodes",), plain(node, fields["nodes"]), counted=True))
        parts += [Part(("edges",), plain(edge, fields["edges"])) for edge in edges[index]]
    return parts


def _graph_answer(name: str, graph: Graph, asked: GetLineage | GetImpact, fields: Shown) -> Json:
    """Answer with one page of a graph.

    Parameters
    ----------
    name
        The tool's name.
    graph
        The whole graph, as the SDK read it.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    return document_answer(
        {"nodes": [], "edges": []},
        _graph_parts(graph, fields),
        question=_question(name, asked),
        cursor=asked.cursor,
        limit=asked.limit,
    )


def _get_lineage(client: Client, asked: GetLineage, fields: Shown) -> Json:
    """Run ``get_lineage``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    graph = client.graph.lineage(
        asked.environment,
        _column_node(asked.node, asked.column),
        direction=asked.direction,
        depth=asked.depth,
        lang=asked.lang,
    )
    return _graph_answer("get_lineage", graph, asked, fields)


def _get_impact(client: Client, asked: GetImpact, fields: Shown) -> Json:
    """Run ``get_impact``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    graph = client.graph.impact(
        asked.environment,
        _column_node(asked.node, asked.column),
        key=asked.key,
        lang=asked.lang,
    )
    return _graph_answer("get_impact", graph, asked, fields)


def _find_join_path(client: Client, asked: FindJoinPath, fields: Shown) -> Json:
    """Run ``find_join_path``.

    Parameters
    ----------
    client
        The client to ask with.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    head = plain(
        client.graph.join_path(
            asked.environment, asked.from_table, asked.to_table, lang=asked.lang
        ),
        fields,
    )
    parts = parts_of(head, [("paths",)])
    question = _question("find_join_path", asked)
    return document_answer(head, parts, question=question, cursor=asked.cursor)


TOOLS: tuple[Tool, ...] = (
    Tool(
        name="list_environments",
        title="List environments",
        description="List the environments you may read, such as dev and prod. Every other tool "
        "takes one of these names.",
        arguments=ListEnvironments,
        answer=Environment,
        listed=True,
        fields=shown(
            "name",
            "is_protected",
        ),
        run=_list_environments,
    ),
    Tool(
        name="search_catalog",
        title="Search the catalog",
        description="Find tables, columns, runs, people and glossary terms of an environment by a "
        "text in their name, label or description; the best matches come first. Start here when "
        "you know what the data is about but not its table.",
        arguments=SearchCatalog,
        answer=SearchHit,
        listed=True,
        fields=shown(
            "kind",
            "name",
            "matched",
            "snippet",
            "namespace",
            "table",
            "table_kind",
            "model_kind",
            "column",
            "column_type",
            "term",
            "repository",
            "job",
            "status",
            "started_at",
        ),
        run=_search_catalog,
    ),
    Tool(
        name="list_tables",
        title="List tables",
        description="List the tables and views of an environment by name, with their size, "
        "freshness, owner and health. describe_table shows the columns of one.",
        arguments=ListTables,
        answer=TableListItem,
        listed=True,
        fields=shown(
            "namespace",
            "name",
            "kind",
            "model_kind",
            "state",
            "owner.name",
            "row_count",
            "size_bytes",
            "last_write_at",
            "readers_7d",
            "health_summary.state",
            "health_summary.text",
            "defined_by.repository",
            "defined_by.path",
        ),
        run=_list_tables,
    ),
    Tool(
        name="describe_table",
        title="Describe a table",
        description="Show one table or view: its columns with types and descriptions, what a row "
        "stands for, its key, measures and references to other tables, its glossary terms and, "
        "for a view, its SQL; sql is null for every other kind, and get_definition shows what "
        "builds it. Read this before you write a query. The columns and rows are those of the last "
        "run, the grain, key, measures and references those of the deployed project: after a "
        "deploy they may differ until the next run.",
        arguments=DescribeTable,
        answer=Table,
        listed=False,
        fields=shown(
            "namespace",
            "name",
            "kind",
            "label",
            "description",
            "columns.name",
            "columns.type",
            "columns.nullable",
            "columns.label",
            "columns.description",
            "columns.terms.key",
            "columns.terms.name",
            "model.kind",
            "model.grain",
            "model.key",
            "model.key_none",
            "model.measures.column",
            "model.measures.label",
            "model.measures.description",
            "model.measures.aggregation",
            "model.measures.additivity",
            "model.measures.not_over",
            "model.measures.unit",
            "model.measures.currency",
            "model.references.column",
            "model.references.target",
            "model.references.target_column",
            "model.references.target_exists",
            "model.references.at",
            "model.hidden_references",
            "model.checks.check",
            "model.checks.outcome",
            "model.checks.failing_rows",
            "model.checks.error",
            "model.checks.finished_at",
            "terms.key",
            "terms.name",
            "sql",
            "references.name",
            "hidden_references",
            "content_message",
            "credential_message",
            "state",
            "state_message",
            "row_count",
            "size_bytes",
            "last_write_at",
            "readers_7d",
            "expires_at",
            "owner.name",
            "health_summary.state",
            "health_summary.text",
            "defined_by.repository",
            "defined_by.path",
        ),
        run=_describe_table,
        notes={
            "sql": "A view's SELECT; null for every other kind. A view's is null too when you may "
            "not see it: hidden_references is then not 0, or content_message says why.",
            "content_message": "Why a view's sql is withheld although you may read every table it "
            "names, and what to do; null otherwise.",
        },
    ),
    Tool(
        name="get_definition",
        title="Get a table's definition",
        description="Show the project file that builds a table, as it is deployed: repository, "
        "path, line, commit and the SQL or Python text. A deploy takes effect with the next run: "
        "when deployed_at is later than the last_write_at of describe_table, the table may still "
        "be as an earlier text built it; after a rollback the two do not tell. When the text is "
        "not shown, message says why. Reading the text is recorded in the audit log.",
        arguments=GetDefinition,
        answer=TableDefinitionFile,
        listed=False,
        fields=shown(
            "defined",
            "repository",
            "path",
            "line",
            "commit",
            "deployed_at",
            "browse_url",
            "content",
            "message",
            "hidden_message",
        ),
        run=_get_definition,
        notes={
            "message": "Why content is null, and what to do; null when there is a text.",
            "deployed_at": "When the project version with this text was first deployed to the "
            "environment. The table is built from it by the next run.",
        },
    ),
    Tool(
        name="list_terms",
        title="List glossary terms",
        description="List the business terms of an environment's glossary: what each means and "
        "which tables and columns it stands for.",
        arguments=ListTerms,
        answer=Term,
        listed=True,
        fields=shown(
            "key",
            "name",
            "definition",
            "synonyms",
            "owner",
            "repository",
            "links.table",
            "links.column",
            "links.kind",
            "links.missing",
            "related.key",
            "related.name",
        ),
        run=_list_terms,
    ),
    Tool(
        name="get_lineage",
        title="Get lineage",
        description="Show which tables and assets feed a table or column, and which it feeds. An "
        "edge of the kind builds goes from an asset to its table, one of the kind reads from an "
        "asset to a table it reads.",
        arguments=GetLineage,
        answer=Graph,
        listed=False,
        fields=shown(
            "nodes.id",
            "nodes.kind",
            "nodes.name",
            "nodes.label",
            "nodes.distance",
            "nodes.table",
            "nodes.column",
            "nodes.column_type",
            "nodes.table_type",
            "nodes.model_kind",
            "nodes.connection_kind",
            "nodes.owner",
            "nodes.repository",
            "edges.kind",
            "edges.source",
            "edges.target",
        ),
        run=_get_lineage,
    ),
    Tool(
        name="get_impact",
        title="Get the impact of a change",
        description="List everything that depends on a table, a column or a table's key, with the "
        "reason for each. Ask before a change. may_use marks what may use it without naming it: "
        "for an asset or a table, look at its SQL with get_definition, which takes the name of "
        "either; the SQL of a check or a row filter is not shown by these tools.",
        arguments=GetImpact,
        answer=Graph,
        listed=False,
        fields=shown(
            "nodes.id",
            "nodes.kind",
            "nodes.name",
            "nodes.label",
            "nodes.distance",
            "nodes.table",
            "nodes.column",
            "nodes.column_type",
            "nodes.table_type",
            "nodes.model_kind",
            "nodes.connection_kind",
            "nodes.owner",
            "nodes.repository",
            "nodes.reason",
            "nodes.may_use",
            "edges.kind",
            "edges.source",
            "edges.target",
        ),
        run=_get_impact,
        notes={
            "nodes.name": "A name to read: a dotted table, a table and its column, a term's key; "
            "for an asset the dotted table it builds, which get_definition takes.",
            "nodes.may_use": "Whether it may use what you asked about without naming it. "
            "For an asset or a table, read its text with get_definition; the SQL of a check or a "
            "row filter is not shown by these tools.",
        },
    ),
    Tool(
        name="find_join_path",
        title="Find a join path",
        description="Show how two tables join over the references their projects declare: the "
        "columns of each step, and fans_out where one row may meet many, which makes a sum "
        "count rows twice.",
        arguments=FindJoinPath,
        answer=JoinPaths,
        listed=False,
        fields=shown(
            "paths.steps.from_name",
            "paths.steps.from_columns",
            "paths.steps.from_grain",
            "paths.steps.to_name",
            "paths.steps.to_columns",
            "paths.steps.to_grain",
            "paths.steps.direction",
            "paths.steps.fans_out",
            "reason",
            "more_paths",
        ),
        run=_find_join_path,
    ),
)
"""Every tool, in the order in which agents and the reference see them."""
