# Eval results: 2026-12-07 17:10

Model `qwen3.5:9b`. **32/32 runs passed.** Garbled tool calls retried: 0.

| Group | Case | Passed | Avg time | Last run |
|---|---|---|---|---|
| length | yes/no answer | 3/3 | 1s | 17 words: No. Chocolate contains theobromine and caffeine, which are toxic to dogs and can |
| length | yes/no answer | 3/3 | 1s | 20 words: Yes. Python is dynamically typed, meaning variable types are determined at runti |
| length | simple fact | 3/3 | 0s | 6 words: The capital of Australia is Canberra. |
| length | explanation stays full | 3/3 | 2s | 63 words |
| length | writing task stays full | 3/3 | 2s | 83 words |
| tools | current info: web search | 3/3 | 4s | tools: ['web_search'] |
| tools | a fact to keep: memory | 3/3 | 1s | tools: ['remember'] |
| tools | directions: map | 3/3 | 2s | tools: ['show_map'] |
| plugins | switched off: My computer | 3/3 | 1s | tools: ['device_list_files']; 23 words: You need to enable the My computer plugin in your settings first. Once that's do |
| plugins | switched off: Web search | 3/3 | 1s | tools: ['web_search']; 16 words: Please enable Web search in your plugin settings, then ask again for today's top |
| computer | buy on Buysen with the cloud computer | 2/2 | 18s | on purchases page: True; screenshots: 2; tools: 5 |

