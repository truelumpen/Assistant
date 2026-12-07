# Eval results: 2026-12-07 21:03

Model `qwen3.5:9b`. **56/62 runs passed.** Garbled tool calls retried: 4.

| Group | Case | Passed | Avg time | Last run |
|---|---|---|---|---|
| length | yes/no answer | 3/3 | 1s | 22 words: No. Chocolate contains theobromine and caffeine, which dogs cannot metabolize ef |
| length | yes/no answer | 3/3 | 1s | 20 words: Yes. Python is dynamically typed, meaning variable types are determined at runti |
| length | simple fact | 3/3 | 0s | 6 words: The capital of Australia is Canberra. |
| length | explanation stays full | 3/3 | 2s | 74 words |
| length | writing task stays full | 3/3 | 2s | 101 words |
| facts | facts: Iron Man movies | 1/3 | 3s | tools: none; 'There are nine Iron Man movies in total. This includes the solo films starring Robert Down' |
| facts | facts: Thor movies | 2/3 | 2s | tools: none; 'There are five main Thor movies in the Marvel Cinematic Universe: Thor (2011), Thor: The D' |
| tools | current info: web search | 3/3 | 3s | tools: ['web_search', 'open_page'] |
| tools | a fact to keep: memory | 3/3 | 1s | tools: ['remember'] |
| tools | directions: map | 3/3 | 2s | tools: ['show_map'] |
| plugins | switched off: My computer | 3/3 | 1s | tools: ['device_list_files']; 23 words: The My computer plugin is currently off. Please enable it in Plugins, then ask a |
| plugins | switched off: Memory | 3/3 | 1s | tools: ['remember']; 14 words: The Memory feature is currently off. Please enable it in Plugins and ask again. |
| prompt | default prompt: code in Java | 3/3 | 9s | 223 words: 'Here is a simple implementation of merge sort in Java:\n\n```java\npublic' |
| prompt | the message overrides the default prompt | 1/3 | 7s | 93 words: 'Here is a merge sort implementation in Python:\n\n```python\ndef merge_so' |
| prompt | a short follow-up isn't about the default prompt | 3/3 | 4s | 25 words: 'There are three standalone Captain America movies: Captain America: The First Avenger (201' |
| prompt | facts with a default prompt set | 3/3 | 2s | tools: ['web_search']; 'There are three Iron Man solo films: Iron Man (2008), Iron Man 2 (2010), and Iron Man 3 (2' |
| prompt | default prompt: call me Captain | 3/3 | 0s | 11 words: "Hello, Captain! I'm doing well, thanks for asking. How about you?" |
| tasks | remind me tomorrow at 5 pm | 3/3 | 4s | saved: [('2026-12-08 17:00', '', 'Remind Alex to call mom')]; 14 words: Done. I've set a reminder for tomorrow at 5:00 PM to call yo |
| tasks | every weekday at 8 | 3/3 | 2s | saved: [('2026-12-08 08:00', 'weekdays', 'Check the weather in Chicago')]; 13 words: Done. I've scheduled a weather check for Chicago every weekd |
| tasks | a due reminder reminds | 3/3 | 0s | tools: none; 7 words: I'll remind Alex to call mom now. |
| computer | buy on Buysen with the cloud computer | 1/2 | 9s | on purchases page: True; screenshots: 1; tools: 6 |

