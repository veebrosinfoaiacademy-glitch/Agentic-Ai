import { api } from './client'

export function getKnowledgeConfig() {
  return api.get('/knowledge/config')
}

export function loadSamples() {
  return api.post('/knowledge/samples')
}

export function listSources() {
  return api.get('/knowledge/sources')
}

export function getSource(sourceId) {
  return api.get(`/knowledge/sources/${sourceId}`)
}

export function uploadSource(file) {
  const formData = new FormData()
  formData.append('file', file)
  return api.post('/knowledge/sources', formData, {
    headers: { 'Content-Type': undefined },
  })
}

export function deleteSource(sourceId) {
  return api.delete(`/knowledge/sources/${sourceId}`)
}

/** → { active, reference, warnings, coverage, graph } */
export function getOntology() {
  return api.get('/knowledge/ontology')
}

export function saveOntology(name, content) {
  return api.put('/knowledge/ontology', { name, content })
}

export function getOntologyRdf(name) {
  return api.get('/knowledge/ontology/rdf', { params: { name } })
}

/** mode: "agent" | "rag" | "csl" | "crew" */
export function askQuestion(question, mode) {
  return api.post('/knowledge/ask', { question, mode })
}

export function evaluateAnswer(question, answer, evidence, expectedAnswer, method) {
  return api.post('/knowledge/evaluate', {
    question,
    answer,
    evidence,
    expected_answer: expectedAnswer?.trim() || undefined,
    method,
  })
}
