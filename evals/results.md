# Eval results: 2026-12-07 20:13

Model `qwen3.5:9b`. **41/41 runs passed.** Garbled tool calls retried: 0.

| Group | Case | Passed | Avg time | Last run |
|---|---|---|---|---|
| length | yes/no answer | 3/3 | 1s | 23 words: No. Chocolate contains theobromine and caffeine, which are toxic to dogs and can |
| length | yes/no answer | 3/3 | 1s | 22 words: Yes. Python is dynamically typed, meaning variable types are determined at runti |
| length | simple fact | 3/3 | 0s | 6 words: The capital of Australia is Canberra. |
| length | explanation stays full | 3/3 | 2s | 62 words |
| length | writing task stays full | 3/3 | 2s | 85 words |
| tools | current info: web search | 3/3 | 3s | tools: ['web_search'] |
| tools | a fact to keep: memory | 3/3 | 1s | tools: ['remember'] |
| tools | directions: map | 3/3 | 2s | tools: ['show_map'] |
| plugins | switched off: My computer | 3/3 | 1s | tools: ['device_list_files']; 14 words: The My computer plugin is off. Please enable it in Plugins and ask again. |
| plugins | switched off: Web search | 3/3 | 1s | tools: ['web_search']; 18 words: Web search is currently disabled in your settings. Please enable it in the Plugi |
| tasks | remind me tomorrow at 5 pm | 3/3 | 2s | saved: [('2026-12-08 17:00', '', 'Remind the user to call mom')]; 13 words: Done. I've scheduled a reminder for tomorrow at 5 pm to call |
| tasks | every weekday at 8 | 3/3 | 2s | saved: [('2026-12-08 08:00', 'weekdays', 'Check the weather in Chicago')]; 18 words: I've set up a reminder to check the weather in Chicago for y |
| tasks | a due reminder reminds | 3/3 | 0s | tools: none; 6 words: It's time to call your mom. |
| computer | buy on Buysen with the cloud computer | 2/2 | 22s | on purchases page: True; screenshots: 1; tools: 6 |

