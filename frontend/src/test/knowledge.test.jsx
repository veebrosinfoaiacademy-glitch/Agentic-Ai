import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import * as authApi from '../api/auth'
import * as knowledgeApi from '../api/knowledge'
import { FAKE_USER, TOKEN_KEY, apiError, renderApp } from './utils'

vi.mock('../api/auth')
vi.mock('../api/knowledge')
vi.mock('../api/usage')

const RAG_RESULT = {
  question: 'How long do refunds take?',
  mode: 'rag',
  router: 'fixed: RAG only',
  answer: 'Seven days [S1].',
  generation: 'llm',
  model: 'm',
  paths_run: ['rag_documents'],
  trace: [{ tool: 'search_documents', input: { query: 'x' }, status: 'ok', new_evidence: ['S1'], result: 'r' }],
  evidence: [{ ref: 'S1', id: 'p#chunk-1', kind: 'passage', text: 'Refunds take 7 days.', source_id: 'p', run_id: 'abcdef1234' }],
  graph: null,
  warnings: [],
}

beforeEach(() => {
  localStorage.setItem(TOKEN_KEY, 'stored.jwt.value')
  authApi.getCurrentUser.mockResolvedValue(FAKE_USER)
  knowledgeApi.getKnowledgeConfig.mockResolvedValue({ llm_configured: false })
  knowledgeApi.listSources.mockResolvedValue({ sources: [] })
  knowledgeApi.getOntology.mockResolvedValue({ active: null, reference: null, coverage: null, graph: null })
})

describe('Knowledge Agent page', () => {
  it('says when it is offline and shows no graph for a RAG answer', async () => {
    knowledgeApi.askQuestion.mockResolvedValue(RAG_RESULT)
    const user = userEvent.setup()
    renderApp('/knowledge')

    expect(await screen.findByText(/offline mode/i)).toBeInTheDocument()
    await user.type(screen.getByLabelText('Question'), 'How long do refunds take?')
    await user.click(screen.getByRole('button', { name: 'Ask' }))

    expect(await screen.findByText('Seven days [S1].')).toBeInTheDocument()
    expect(screen.getByText('RAG: documents')).toBeInTheDocument()
    expect(screen.queryByText('Graph retrieval')).not.toBeInTheDocument()
  })

  it('sends an expected answer and lists the context scores', async () => {
    knowledgeApi.askQuestion.mockResolvedValue(RAG_RESULT)
    knowledgeApi.evaluateAnswer.mockResolvedValue({
      method: 'heuristic',
      metrics: [{ metric: 'contextual_recall', score: 1, threshold: 0.5, direction: 'min', passed: true }],
      not_measured: [],
      unsupported_claims: [],
      explanation: '',
      threshold_note: '',
    })
    const user = userEvent.setup()
    renderApp('/knowledge')

    await user.type(await screen.findByLabelText('Question'), 'How long do refunds take?')
    await user.click(screen.getByRole('button', { name: 'Ask' }))
    await user.type(await screen.findByLabelText('Expected answer (optional)'), 'Seven days.')
    await user.click(screen.getByRole('button', { name: 'Run checks' }))

    expect(await screen.findByText(/contextual recall/i, { selector: 'li' })).toBeInTheDocument()
    expect(knowledgeApi.evaluateAnswer).toHaveBeenCalledWith(
      RAG_RESULT.question,
      RAG_RESULT.answer,
      ['Refunds take 7 days.'],
      'Seven days.',
      undefined,
    )
  })

  it('lists why an ontology was rejected', async () => {
    knowledgeApi.saveOntology.mockRejectedValue(
      apiError('ONTOLOGY_INVALID', 'The ontology is not valid.', { details: ["'@graph' is required."] }),
    )
    const user = userEvent.setup()
    renderApp('/knowledge')

    await user.type(await screen.findByLabelText('JSON-LD'), 'x')
    await user.click(screen.getByRole('button', { name: 'Validate and save' }))

    expect(await screen.findByText("'@graph' is required.")).toBeInTheDocument()
  })
})
